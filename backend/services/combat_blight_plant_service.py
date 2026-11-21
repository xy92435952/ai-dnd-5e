"""Author-bound noncreature plants and durable, original Blight applications.

The caller owns the real CON roll, payment and transaction. This service never
rolls, commits, invents plant statistics, or applies creature damage hooks.
"""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from schemas.authored_module import AuthoredCombatStart
from schemas.gameplay import FactVisibility
from schemas.plant import BlightPlantApplication, PlantProfile
from services.combat_object_service import _bound_object, _point, _present, _visible
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.module_content import get_module_content
from services.weapon_bond_service import plane_of, read
from services.world_state_service import current_location_id

BINDINGS = '_plant_bindings'


def _fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def is_blight_plant(session, identity):
    entity = read_gameplay_state(session).world.entities.get(str(identity))
    return entity is not None and entity.kind == 'object' and entity.plant is not None


def _bound_plant(session, combat, identity, *, state=None):
    state = state or read_gameplay_state(session)
    entity = state.world.entities.get(identity)
    binding = (combat.grid_data or {}).get(BINDINGS) or {}
    if (str(combat.session_id) != str(session.id) or binding.get('version') != 1
            or binding.get('location_id') != current_location_id(session)
            or binding.get('plane') != plane_of(None, session)
            or identity not in binding.get('plant_ids', []) or entity is None
            or entity.kind != 'object' or entity.plant is None or not _present(entity, session)
            or str(entity.state.get('current_plane') or binding['plane']).casefold() != binding['plane'].casefold()):
        raise HTTPException(400, '此植物没有当前战场的可信身份或位置。')
    if entity.object_combat is not None:
        # A mixed instance follows its original object/carrier/movement binding.
        return _bound_object(session, combat, identity, state=state)
    point = _point((binding.get('positions') or {}).get(identity))
    if (point is None or (binding.get('geometry_revisions') or {}).get(identity) != entity.plant.geometry_revision):
        raise HTTPException(400, '此植物没有当前战场的可信身份或位置。')
    return entity, point


def bind_authored_combat_plants(session, combat, module, *, authored_positions):
    """Call after object binding. Reads current HP/withering; never resets them."""
    from services.physical_space_service import is_authored_module
    if not authored_positions or not is_authored_module(module):
        return False
    location = current_location_id(session)
    scene = next((row for index, row in enumerate(get_module_content(module).get('scenes') or [])
        if isinstance(row, dict) and (row.get('id') or f'scene_{index}') == location), None)
    if not scene or not scene.get('combat_start'):
        return False
    try:
        layout = AuthoredCombatStart.model_validate(scene['combat_start'])
    except (ValidationError, TypeError):
        return False
    state = read_gameplay_state(session)
    plane = plane_of(None, session)
    positions, revisions = {}, {}
    for identity, cell in layout.objects.items():
        entity = state.world.entities.get(identity)
        if (entity is None or entity.kind != 'object' or entity.plant is None
                or not _present(entity, session) or identity in (combat.entity_positions or {})
                or str(entity.state.get('current_plane') or plane).casefold() != plane.casefold()):
            continue
        if entity.object_combat is not None:
            try:
                _, position = _bound_object(session, combat, identity, state=state)
            except HTTPException:
                continue
            revision = entity.object_combat.geometry_revision
        else:
            if entity.plant.geometry_revision != 0:
                continue
            position, revision = cell.model_dump(), entity.plant.geometry_revision
        positions[identity], revisions[identity] = position, revision
    if not positions:
        return False
    combat.grid_data = {**(combat.grid_data or {}), BINDINGS: {
        'version': 1, 'location_id': location, 'plane': plane, 'plant_ids': list(positions),
        'positions': positions, 'geometry_revisions': revisions}}
    flag_modified(combat, 'grid_data')
    return True


def _health(entity):
    return entity.object_combat if entity.object_combat is not None else entity.plant


def prepare_blight_plant(session, combat, caster, target_id, *, validate_range=True):
    from services.combat_banishment_service import is_banished
    from services.combat_fear_service import can_see_fear_source
    from services.combat_spell_target_service import validate_spell_range
    entity, position = _bound_plant(session, combat, str(target_id))
    caster_id = str(read(caster, 'id'))
    origin = _point((combat.entity_positions or {}).get(caster_id))
    if not _visible(entity, caster_id):
        raise HTTPException(400, '此植物没有当前战场的可信身份或位置。')
    if origin is None or is_banished(caster):
        raise HTTPException(400, '施法者必须在当前战场且有有效位置。')
    if plane_of(caster, session).casefold() != str(entity.state.get('current_plane') or plane_of(None, session)).casefold():
        raise HTTPException(400, '植物必须与施法者位于同一位面。')
    if not can_see_fear_source(caster, {'id': entity.id}, origin, position, combat.grid_data or {}):
        raise HTTPException(400, '枯萎术需要能看见植物，且不能隔着实体障碍。')
    if validate_range:
        validate_spell_range(target_ids=[entity.id], positions={caster_id: origin, entity.id: position},
            caster_id=caster_id, spell_range_ft='30 ft')
        if abs(origin.get('z', 0) - position.get('z', 0)) > 30:
            raise HTTPException(400, '植物超出枯萎术的 30 尺射程。')
    profile, health = entity.plant, _health(entity)
    if profile.withered or health.hp_current is not None and health.hp_current <= 0:
        raise HTTPException(400, '这个植物已经枯死或被摧毁。')
    if profile.magical is None:
        raise HTTPException(400, '植物的魔法性质尚无可信记录，不能推断。')
    if profile.magical and (profile.con_save_bonus is None or profile.necrotic_response is None
            or health.hp_current is None or health.hp_max is None):
        raise HTTPException(400, '魔法植物需要明确的体质豁免、生命值和坏死伤害响应。')
    original = profile.model_dump(mode='json', exclude={'applications'})
    original['hp_owner'] = 'object' if entity.object_combat is not None else 'plant'
    original['hp_current'], original['hp_max'] = health.hp_current, health.hp_max
    original['damage_threshold'] = health.damage_threshold
    return {'version': 1, 'kind': 'blight_plant', 'id': entity.id, 'name': entity.name,
        'session_id': str(session.id), 'combat_id': str(combat.id), 'location_id': entity.location_id,
        'plane': plane_of(None, session), 'position': deepcopy(position),
        'geometry_revision': health.geometry_revision,
        'phase': 'magical' if profile.magical else 'wither',
        'con_save_bonus': profile.con_save_bonus if profile.magical else None,
        'profile': original, 'visibility': entity.visibility.model_dump(mode='json'),
        'public_visible': entity.visibility.scope == 'party'}


def validate_blight_plant_snapshot(session, combat, snapshot):
    """Validate saved facts only. Live statistics cannot repair a paid record."""
    if (not isinstance(snapshot, dict) or type(snapshot.get('version')) is not int or snapshot['version'] != 1
            or snapshot.get('kind') != 'blight_plant' or snapshot.get('combat_id') != str(combat.id)
            or snapshot.get('session_id') != str(session.id) or str(combat.session_id) != str(session.id)
            or not isinstance(snapshot.get('id'), str) or not snapshot['id']
            or not isinstance(snapshot.get('name'), str) or not snapshot['name']
            or not isinstance(snapshot.get('location_id'), str) or not isinstance(snapshot.get('plane'), str)
            or _point(snapshot.get('position')) is None
            or type(snapshot.get('geometry_revision')) is not int or snapshot['geometry_revision'] < 0):
        raise HTTPException(409, '枯萎术缺少原植物身份与位置快照。')
    raw = deepcopy(snapshot.get('profile'))
    if not isinstance(raw, dict) or raw.get('hp_owner') not in {'object', 'plant'}:
        raise HTTPException(409, '枯萎术缺少原植物属性快照。')
    owner = raw.pop('hp_owner')
    try:
        profile = PlantProfile.model_validate(raw, strict=True)
        visibility = FactVisibility.model_validate(snapshot.get('visibility'), strict=True)
    except (ValidationError, TypeError):
        raise HTTPException(409, '枯萎术缺少原植物属性快照。') from None
    if (profile.magical is None or profile.withered
            or snapshot.get('phase') != ('magical' if profile.magical else 'wither')
            or type(snapshot.get('public_visible')) is not bool
            or snapshot['public_visible'] != (visibility.scope == 'party')
            or profile.magical and (profile.con_save_bonus is None or profile.necrotic_response is None
                or profile.hp_current is None or profile.hp_current <= 0
                or type(snapshot.get('con_save_bonus')) is not int
                or snapshot['con_save_bonus'] != profile.con_save_bonus)):
        raise HTTPException(409, '枯萎术缺少原植物资格或体质豁免。')
    entity = read_gameplay_state(session).world.entities.get(snapshot['id'])
    if (entity is None or entity.kind != 'object' or entity.plant is None
            or (entity.object_combat is not None) != (owner == 'object')):
        raise HTTPException(409, '原植物或唯一生命值记录已不存在，不能转移结算。')
    return snapshot


def apply_blight_plant(session, combat, snapshot, *, application_id, base_damage=0, save_result=None):
    validate_blight_plant_snapshot(session, combat, snapshot)
    if (not isinstance(application_id, str) or not application_id
            or type(base_damage) is not int or base_damage < 0):
        raise HTTPException(409, '枯萎术缺少原结算身份。')
    magical = snapshot['phase'] == 'magical'
    if (magical and (not isinstance(save_result, dict) or save_result.get('ability') != 'con'
            or type(save_result.get('success')) is not bool)
            or not magical and (base_damage != 0 or save_result is not None)):
        raise HTTPException(409, '枯萎术缺少原体质豁免或自动枯死事实。')
    fingerprint = _fingerprint(snapshot)
    outcome = _fingerprint({'base_damage': base_damage, 'save_result': save_result})
    state = read_gameplay_state(session)
    entity = state.world.entities[snapshot['id']]
    previous = entity.plant.applications.get(application_id)
    if previous is not None:
        if (previous.combat_id, previous.snapshot_fingerprint, previous.outcome_fingerprint) != (
                str(combat.id), fingerprint, outcome):
            raise HTTPException(409, '原枯萎术不能更换植物、豁免或伤害结果。')
        return deepcopy(previous.result)
    if (snapshot['location_id'] != current_location_id(session)
            or snapshot['plane'] != plane_of(None, session)):
        raise HTTPException(409, '原植物受术场景已失效。')
    result = {'id': entity.id, 'name': snapshot['name'], 'target_kind': 'plant',
        'effect': 'damage' if magical else 'wither', 'position': deepcopy(snapshot['position']),
        'public_visible': snapshot['public_visible'], '_plant_visibility': deepcopy(snapshot['visibility'])}
    if magical:
        profile, health = snapshot['profile'], _health(entity)
        if health.hp_current is None or health.hp_max is None:
            raise HTTPException(409, '原植物的生命值记录已失效。')
        raw = base_damage // 2 if save_result['success'] else base_damage
        response = profile['necrotic_response']
        adjusted = (0 if response == 'immune' else raw // 2 if response == 'resistant'
            else raw * 2 if response == 'vulnerable' else raw)
        amount = adjusted if adjusted >= profile['damage_threshold'] else 0
        before = health.hp_current
        health.hp_current = max(0, before-amount)
        if health.hp_current == 0:
            entity.plant.withered = True
        result.update(damage=amount, damage_type='necrotic', hp_before=before,
            hp_current=health.hp_current, hp_max=health.hp_max, save=deepcopy(save_result))
    else:
        entity.plant.withered = True
    result['withered'] = entity.plant.withered
    entity.plant.applications[application_id] = BlightPlantApplication(combat_id=str(combat.id),
        snapshot_fingerprint=fingerprint, outcome_fingerprint=outcome, result=deepcopy(result))
    write_gameplay_state(session, state)
    return result


def public_combat_plants(session, combat, viewer_character_id=None):
    state = read_gameplay_state(session)
    rows = []
    for identity in dict.fromkeys(((combat.grid_data or {}).get(BINDINGS) or {}).get('plant_ids') or []):
        try:
            entity, position = _bound_plant(session, combat, identity, state=state)
        except HTTPException:
            continue
        if not _visible(entity, viewer_character_id):
            continue
        row = {'id': entity.id, 'name': entity.name, 'target_kind': 'plant',
            'position': deepcopy(position), 'withered': entity.plant.withered}
        health = _health(entity)
        if health.hp_current is not None:
            row.update(hp_current=health.hp_current, hp_max=health.hp_max)
        rows.append(row)
    return rows
