"""Signed project access requests shared by the CLI and MCP adapters."""


def read(board, project, role):
    action = "project-owners" if role == "owner" else "ring1-members"
    return board.invoke(action, {"project": project})


def change(board, project, role, principal, allowed):
    action = "set-project-owner" if role == "owner" else "set-ring1-member"
    return board.invoke(action, {"project": project, "principal": principal, "allowed": allowed}, write=True)
