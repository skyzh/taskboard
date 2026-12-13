"""Manual record links shared by signed clients."""

MANUAL_LABELS = {
    "related_to": ("Related to", "Related to"),
    "supported_by": ("Supported by", "Supports"),
    "originated_from": ("Originated from", "Follow-ups"),
    "part_of": ("Part of", "Contains"),
    "depends_on": ("Depends on", "Required by"),
}

LABELS = {**MANUAL_LABELS, "contributes_to": ("Contributes to", "Linked work")}


def _author(ticket, goal_id):
    if (ticket is None) == (goal_id is None):
        raise ValueError("Choose exactly one authoring ticket or Goal ID.")
    return {"id": ticket} if ticket is not None else {"goal_id": goal_id}


def save(board, *, ticket, goal_id, kind, target_id, relationship_id):
    data = _author(ticket, goal_id)
    if target_id is None and relationship_id is None:
        raise ValueError("Choose a target to add a relationship or an outgoing relationship ID to edit.")
    data["kind"] = kind
    if target_id is not None:
        data["target_id"] = target_id
    if relationship_id is not None:
        data["relationship_id"] = relationship_id
    return board.invoke("save-relationship", data, write=True)


def remove(board, *, ticket, goal_id, relationship_id):
    data = _author(ticket, goal_id)
    data["relationship_id"] = relationship_id
    return board.invoke("remove-relationship", data, write=True)
