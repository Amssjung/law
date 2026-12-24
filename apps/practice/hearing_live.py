"""In-memory hearing sessions. Court-only content never leaves this process store."""

from copy import deepcopy
from threading import Lock, Timer
from uuid import uuid4

_LOCK = Lock()
_EPOCHS = {}
_EXPIRY = {}
MAX_LIVE_ROWS = 100


def epoch(hearing_id):
    with _LOCK:
        return _EPOCHS.setdefault(hearing_id, uuid4().hex)


def _clear(hearing_id):
    _SESSIONS.pop(hearing_id, None)
    _EPOCHS.pop(hearing_id, None)
    timer = _EXPIRY.pop(hearing_id, None)
    if timer:
        timer.cancel()


def _expire(hearing_id, expected):
    with _LOCK:
        if _EPOCHS.get(hearing_id) == expected and not _CONNECTIONS.get(hearing_id):
            _clear(hearing_id)


_SESSIONS: dict[int, dict] = {}
_CONNECTIONS: dict[int, dict[str, int]] = {}


def reset_live_sessions() -> None:
    with _LOCK:
        for hid in list(_EXPIRY):
            _clear(hid)
        _EPOCHS.clear()
        _SESSIONS.clear()
        _CONNECTIONS.clear()


def _empty() -> dict:
    return {"utterances": [], "notes": [], "prompt": None, "queue": []}


def append_live(hearing_id: int, device_id: int, collection: str, item: dict, prompt=None, *, expected) -> bool:
    # Keep the device association even when the HTTP request preceded the socket.
    with _LOCK:
        if _EPOCHS.get(hearing_id) != expected:
            return False
        if hearing_id not in _CONNECTIONS and hearing_id not in _EXPIRY:
            timer = Timer(60, _expire, args=(hearing_id, expected))
            timer.daemon = True
            _EXPIRY[hearing_id] = timer
            timer.start()
        session = _SESSIONS.setdefault(hearing_id, _empty())
        session.setdefault("devices", set()).add(device_id)
        session[collection].append(item)
        del session[collection][:-MAX_LIVE_ROWS]
        if prompt:
            if session["prompt"] and session["prompt"].get("_pack") != prompt.get("_pack"):
                session["queue"].clear()
            session["prompt"] = prompt
            session["queue"].append({"body": prompt["queue"], "speaker": item["speaker"]})
            del session["queue"][:-MAX_LIVE_ROWS]
        return True


def _snapshot(hearing_id):
    session = _SESSIONS.get(hearing_id)
    return deepcopy({key: session[key] for key in _empty()}) if session else _empty()


def snapshot(hearing_id: int) -> dict:
    with _LOCK:
        return _snapshot(hearing_id)


def live_state(hearing_id):
    with _LOCK:
        return _snapshot(hearing_id), _EPOCHS.setdefault(hearing_id, uuid4().hex)


def wipe(hearing_id: int) -> None:
    with _LOCK:
        _clear(hearing_id)


def forget_prompt(hearing_id, prompt):
    with _LOCK:
        session = _SESSIONS.get(hearing_id)
        if session and session["prompt"] == prompt:
            session["prompt"] = None
            session["queue"].clear()


def remember_connection(hearing_id: int, channel_name: str, device_id: int) -> None:
    with _LOCK:
        timer = _EXPIRY.pop(hearing_id, None)
        if timer:
            timer.cancel()
        _CONNECTIONS.setdefault(hearing_id, {})[channel_name] = device_id


def forget_connection(hearing_id: int, channel_name: str) -> None:
    with _LOCK:
        channels = _CONNECTIONS.get(hearing_id)
        if not channels or channel_name not in channels:
            return
        del channels[channel_name]
        if not channels:
            del _CONNECTIONS[hearing_id]
            _clear(hearing_id)


def revoke_device(device_id: int) -> tuple[set[int], list[str]]:
    """Discard temporary data only in hearings used by this device."""
    with _LOCK:
        affected = {hid for hid, data in _SESSIONS.items() if device_id in data["devices"]}
        closed = []
        for hid, channels in list(_CONNECTIONS.items()):
            for name, owner in list(channels.items()):
                if owner == device_id:
                    affected.add(hid)
                    closed.append(name)
                    del channels[name]
            if not channels:
                del _CONNECTIONS[hid]
        for hid in affected:
            _clear(hid)
        return affected, closed


def live_text_blob(hearing_id: int) -> str:
    data = snapshot(hearing_id)
    parts = []
    for row in data["utterances"] + data["notes"] + data["queue"]:
        parts.append(str(row.get("body") or ""))
        parts.append(str(row.get("speaker") or ""))
    prompt = data.get("prompt") or {}
    parts.append(str(prompt.get("headline") or ""))
    parts.append(str(prompt.get("detail") or ""))
    for item in prompt.get("citations") or []:
        parts.append(str(item))
    return "\n".join(part for part in parts if part)
