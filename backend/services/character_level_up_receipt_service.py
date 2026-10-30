"""Private, atomic upgrade receipts survive campaign binding and resource resets."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified


def _entries(character):
    record = character.level_up_receipts
    if record is None:
        return {}
    if not isinstance(record, dict) or record.get('version') != 1 or not isinstance(record.get('entries'), dict):
        raise HTTPException(409, '升级回执记录无法读取，请核实存档。')
    return deepcopy(record['entries'])


def replay_level_up(character, request_id, payload):
    entries = _entries(character)
    if (request_id or '') not in entries:
        return None
    saved = entries[request_id or '']
    if not isinstance(saved, dict) or saved.get('payload') != payload or not isinstance(saved.get('response'), dict):
        raise HTTPException(409, '升级请求编号已用于其他选择')
    return deepcopy(saved['response'])


def remember_level_up(character, request_id, payload, response):
    entries = _entries(character)
    entries[request_id] = {'payload': deepcopy(payload), 'response': deepcopy(response)}
    # Normal level 1–20 advancement needs at most 19 entries. Keep extra room for
    # imported authoring data; an evicted request still fails its expected level.
    entries = dict(list(entries.items())[-40:])
    character.level_up_receipts = {'version': 1, 'entries': entries}
    flag_modified(character, 'level_up_receipts')
