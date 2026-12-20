"""In-memory hearing sessions. Court-only content never leaves this process store."""

from copy import deepcopy
from threading import Lock

_LOCK = Lock()
_SESSIONS: dict[int, dict] = {}
_CONNECTIONS: dict[int, dict[str, int]] = {}


def reset_live_sessions() -> None:
    with _LOCK:
        _SESSIONS.clear()
        _CONNECTIONS.clear()


def _empty() -> dict:
    return {"utterances": [], "notes": [], "prompt": None, "queue": []}


def append_live(hearing_id: int, device_id: int, collection: str, item: dict, prompt=None) -> None:
    # Keep the device association even when the HTTP request preceded the socket.
    with _LOCK:
        session = _SESSIONS.setdefault(hearing_id, _empty())
        session.setdefault("devices", set()).add(device_id)
        session[collection].append(item)
        if prompt:
            session["prompt"] = prompt
            session["queue"].append({"body": prompt["queue"], "speaker": item["speaker"]})


def snapshot(hearing_id: int) -> dict:
    with _LOCK:
        session = _SESSIONS.get(hearing_id)
        return deepcopy({key: session[key] for key in _empty()}) if session else _empty()


def wipe(hearing_id: int) -> None:
    with _LOCK:
        _SESSIONS.pop(hearing_id, None)


def remember_connection(hearing_id: int, channel_name: str, device_id: int) -> None:
    with _LOCK:
        _CONNECTIONS.setdefault(hearing_id, {})[channel_name] = device_id


def forget_connection(hearing_id: int, channel_name: str) -> None:
    with _LOCK:
        channels = _CONNECTIONS.get(hearing_id)
        if not channels or channel_name not in channels:
            return
        del channels[channel_name]
        if not channels:
            del _CONNECTIONS[hearing_id]
            _SESSIONS.pop(hearing_id, None)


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
            _SESSIONS.pop(hid, None)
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
