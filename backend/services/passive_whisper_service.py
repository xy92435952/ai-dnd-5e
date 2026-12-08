"""Resolve exploration whisper candidates without giving the model control of scores or recipients."""

from hashlib import sha256
import json

from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from schemas.passive_whispers import SKILL_LABELS, PassiveWhisperCandidate
from schemas.ws_events import GameplayUpdated
from services.banishment_world_service import present_in_scene
from services.character_control_service import character_operator, is_ai_controlled
from services.dnd_rules import get_incapacitating_reasons
from services.exploration_rules_service import passive_score
from services.world_state_service import current_location_id
from services.ws_manager import ws_manager

TRIGGERED_SCENE_WHISPERS = 'triggered_scene_whispers'


def _scene_candidates(session, module_content):
    scenes = module_content.get('scenes') or []
    if not isinstance(scenes, list):
        return
    location = current_location_id(session)
    authored = [(index, str(scene.get('id') or f'scene_{index}'), scene)
                for index, scene in enumerate(scenes) if isinstance(scene, dict)]
    if location:
        matches = [(scene_id, scene) for _, scene_id, scene in authored if scene_id == location]
    else:
        matches = [(scene_id, scene) for _, scene_id, scene in authored if session.current_scene
                   and session.current_scene in (scene_id, scene.get('name'), scene.get('title'),
                                                 scene.get('location'), scene.get('description'))]
        if not matches:
            index = (session.game_state or {}).get('scene_index', 0)
            matches = [(scene_id, scene) for order, scene_id, scene in authored if order == index]
    if len(matches) != 1:
        return
    scene_id, scene = matches[0]
    rows = scene.get('passive_whispers')
    for row in rows if isinstance(rows, list) else []:
        try:
            candidate = PassiveWhisperCandidate.model_validate(row)
        except ValidationError:
            continue
        authored_id = row.get('id')
        identity = authored_id if isinstance(authored_id, str) and authored_id.strip() else candidate.model_dump()
        key = sha256(json.dumps([scene_id, identity], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        yield key, candidate


async def settle_passive_whispers(db, session, characters, module_content, model_candidates, *, action_visibility=None):
    candidates = [(None, PassiveWhisperCandidate.model_validate(row)) for row in model_candidates]
    candidates.extend(_scene_candidates(session, module_content))
    if not candidates:
        return []

    eligible = [character for character in characters
                if present_in_scene(character, session) and not get_incapacitating_reasons(character)]
    operators = {}
    if session.is_multiplayer:
        for character in eligible:
            # character_operator also returns a driver for AI characters. A
            # player driving AI is not the recipient of that character's whispers.
            if not is_ai_controlled(session, character):
                operator = await character_operator(db, session, character)
                if operator:
                    operators[str(character.id)] = str(operator)
        eligible = [character for character in eligible if str(character.id) in operators]
    if not eligible:
        return []

    stored = (session.game_state or {}).get(TRIGGERED_SCENE_WHISPERS) or []
    triggered = set(stored)
    new_keys = []
    logs = []
    for key, candidate in candidates:
        if key is not None and key in triggered:
            continue
        viewers = (action_visibility or {}).get('visible_to_user_ids') or []
        restricted = key is None and session.is_multiplayer and (
            viewers or (action_visibility or {}).get('scope') in {'private', 'group'})
        passing = []
        for character in eligible:
            if restricted and operators[str(character.id)] not in viewers:
                continue
            score = passive_score(character, candidate.skill)
            if score >= candidate.dc:
                passing.append((score, character))
        if not passing:
            continue

        best_score, best = max(passing, key=lambda pair: pair[0])
        qualifying = [str(character.id) for _, character in passing] if session.is_multiplayer else [str(best.id)]
        visibility = {'scope': 'private' if session.is_multiplayer else 'party', 'character_ids': qualifying}
        if session.is_multiplayer:
            visibility['visible_to_user_ids'] = list(dict.fromkeys(operators[cid] for cid in qualifying))
        logs.append(GameLog(
            session_id=session.id, role='whisper', log_type='skill_whisper',
            content=candidate.content, visibility=visibility,
            dice_result={'kind': 'passive_whisper', 'skill': candidate.skill,
                'skill_label': SKILL_LABELS[candidate.skill], 'passive_score': best_score,
                'character_id': str(best.id), 'character_name': best.name, 'shared': not session.is_multiplayer},
        ))
        if key is not None:
            triggered.add(key)
            new_keys.append(key)

    if new_keys:
        session.game_state = {**(session.game_state or {}), TRIGGERED_SCENE_WHISPERS: [*stored, *new_keys]}
        flag_modified(session, 'game_state')
    return logs


async def notify_passive_whisper_recipients(session, whispers, *, actor_user_id):
    recipients = {uid for log in whispers for uid in log['visibility'].get('visible_to_user_ids', [])
                  if uid != actor_user_id}
    if recipients:
        event = GameplayUpdated(reason='skill_whisper').with_revisions(session_revision=session.session_revision)
        for uid in sorted(recipients):
            await ws_manager.send_to_user(session.id, uid, event)
