"""
state_patch.py — apply the server's state diffs.

After the first full state of a game, the twinleaf server sends `stateChange` payloads
with `isDiff: true`: a one-element list holding a patch for the previous `[players, state]`.
This is a port of `JsonPatch.apply` from ptcg-server/src/game/serializer/json-patch.ts.
Each patch entry is {"op": "add" | "set" | "del" | "move", "path": "a.b.0", "val": ...}.
"""

_MISSING = object()


def apply_patch(root, patch):
    """Apply a list of patch entries to `root` (mutated in place where possible) and return it."""
    for delta in patch:
        if delta["path"] == "":
            root = _apply_op(root, delta)
            continue
        target = _from_path(root, delta["path"])
        if target is None:
            continue  # path no longer exists; the TypeScript version skips these too
        holder, key, value = target
        _assign(holder, key, _apply_op(None if value is _MISSING else value, delta))
    return root


def _apply_op(node, delta):
    op, val = delta["op"], delta["val"]
    if op == "add":
        index, value = val
        node.insert(index, value)
    elif op == "set":
        node = val
    elif op == "del":
        if isinstance(node, list):
            for index in sorted(val, reverse=True):
                del node[index]
        else:
            for key in val:
                node.pop(key, None)
    elif op == "move":
        a, b = val
        node[a], node[b] = node[b], node[a]
    return node


def _from_path(root, path):
    """Return (holder, key, value) for a dotted path. The last key may be missing (value
    is _MISSING) so `set` can create it; a missing intermediate returns None."""
    parts = path.split(".")
    holder, value, key = root, root, None
    for i, part in enumerate(parts):
        if value is _MISSING:
            return None
        holder = value
        key = int(part) if isinstance(holder, list) else part
        value = _get(holder, key)
        if value is _MISSING and i < len(parts) - 1:
            return None
    return holder, key, value


def _get(holder, key):
    if isinstance(holder, list):
        return holder[key] if 0 <= key < len(holder) else _MISSING
    if isinstance(holder, dict):
        return holder.get(key, _MISSING)
    return _MISSING


def _assign(holder, key, value):
    if isinstance(holder, list) and key == len(holder):
        holder.append(value)  # JS `arr[arr.length] = v`
    else:
        holder[key] = value
