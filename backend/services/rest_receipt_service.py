"""Private rest request identities; detailed receipts may expire, execution may not repeat."""
import hashlib
import json

from fastapi import HTTPException


def command_identity(request, *, kind, user_id, rest_id=None, **context):
    owner = {"user_id": user_id} if kind == "rest" else {}
    payload = {"kind": kind, **owner, "rest_id": rest_id,
               "request": request.model_dump(exclude_none=True), **context}
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"kind": kind, **owner, "fingerprint": fingerprint}


def check_command(state, request_id, identity):
    previous = state.rests.commands.get(request_id) if request_id else None
    if previous and any(previous.get(key) != value for key, value in identity.items()):
        raise HTTPException(409, "操作编号已用于其他休息选择，请确认原操作结果")
    return previous


def check_new_revision(session, request):
    if request.expected_revision is not None and request.expected_revision != int(session.session_revision or 0):
        raise HTTPException(409, "队伍状态已改变，本次操作未执行；请查看最新状态后重新选择")


def remember_command(state, request_id, identity, rest_id):
    if request_id:
        state.rests.commands[request_id] = {**identity, "rest_id": rest_id}


def remember_rest_result(state, rest_id, response):
    state.rests.pending = None
    state.rests.results[rest_id] = response
    # Also adopt still-retained legacy receipts before removing their details.
    for key, value in state.rests.results.items():
        state.rests.rest_history[key] = value["rest_type"]
    for key in list(state.rests.results)[:-8]:
        del state.rests.results[key]


def remember_hit_die_result(state, request_id, response):
    state.rests.hit_dice_results[request_id] = response
    for key, value in state.rests.hit_dice_results.items():
        state.rests.hit_die_history[key] = {name: value[name] for name in ("rest_id", "character_id")}
    for key in list(state.rests.hit_dice_results)[:-80]:
        del state.rests.hit_dice_results[key]


def receipt_expired():
    raise HTTPException(410, "这次操作已处理，详细结果已归档；不会再次休息或消耗生命骰，请查看当前角色状态")
