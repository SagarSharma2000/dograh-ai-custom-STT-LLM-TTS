"""Organisation and workspace governance rules.

Everything that decides *who may do what* and *how many of a thing may exist*
lives here, so that routes stay thin and the rules are testable without a
database. The numbers come from the reference model: 100 workspaces per
organisation, 100 organisations owned per user, 50 workspaces per invitation,
50 active API keys per organisation, unlimited members, and at least one owner.

Two rules are load-bearing and are the reason this module exists rather than
inline checks:

* An organisation must always keep at least one owner. The last owner cannot be
  demoted, removed, or leave.
* An organisation owner is admin on every workspace in it, without an explicit
  grant. That is computed here, never stored as a duplicate membership row.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable, Sequence

ORG_ROLES: tuple[str, ...] = ("owner", "member")
WORKSPACE_ROLES: tuple[str, ...] = ("admin", "editor", "viewer")

# Rank allows "at least this role" checks without repeating every comparison.
ORG_ROLE_RANK = {"member": 1, "owner": 2}
WORKSPACE_ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}

MAX_WORKSPACES_PER_ORGANIZATION = 100
MAX_ORGANIZATIONS_OWNED = 100
MAX_WORKSPACES_PER_INVITE = 50
MAX_ACTIVE_API_KEYS_PER_ORGANIZATION = 50


class GovernanceError(Exception):
    """Base class for a rejected governance action.

    ``code`` is stable and safe to surface in an API error body; ``message`` is
    for humans.
    """

    code = "governance_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class LastOwnerError(GovernanceError):
    code = "last_owner"


class WorkspaceLimitError(GovernanceError):
    code = "workspace_limit_reached"


class OrganizationLimitError(GovernanceError):
    code = "organization_limit_reached"


class ApiKeyLimitError(GovernanceError):
    code = "api_key_limit_reached"


class InvitationGrantError(GovernanceError):
    code = "invalid_invitation_grants"


class WorkspaceSelectionError(GovernanceError):
    code = "invalid_workspace_selection"


class DefaultWorkspaceError(GovernanceError):
    code = "invalid_default_workspace"


@dataclass(frozen=True)
class Membership:
    """The minimum a caller needs to know about one membership."""

    workspace_id: int
    role: str


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------


def effective_workspace_role(
    organization_role: str | None, workspace_role: str | None
) -> str | None:
    """The role a user actually holds in a workspace.

    An organisation owner is admin everywhere in that organisation, so ownership
    wins over whatever workspace row exists. Returns ``None`` when the user has
    no access at all.
    """
    if organization_role == "owner":
        return "admin"
    if workspace_role in WORKSPACE_ROLE_RANK:
        return workspace_role
    return None


def has_workspace_role(
    organization_role: str | None, workspace_role: str | None, minimum: str
) -> bool:
    """True when the user's effective workspace role meets ``minimum``."""
    effective = effective_workspace_role(organization_role, workspace_role)
    if effective is None:
        return False
    return WORKSPACE_ROLE_RANK[effective] >= WORKSPACE_ROLE_RANK[minimum]


def has_organization_role(organization_role: str | None, minimum: str) -> bool:
    """True when the user's organisation role meets ``minimum``."""
    if organization_role not in ORG_ROLE_RANK:
        return False
    return ORG_ROLE_RANK[organization_role] >= ORG_ROLE_RANK[minimum]


# ---------------------------------------------------------------------------
# The last-owner rule
# ---------------------------------------------------------------------------


def assert_can_change_organization_role(
    *, current_role: str, new_role: str, owner_count: int
) -> None:
    """Raise if this role change would leave the organisation without an owner.

    A no-op change is allowed even for the last owner, so a caller can resend
    the same role without tripping the rule.
    """
    if current_role not in ORG_ROLE_RANK or new_role not in ORG_ROLE_RANK:
        raise GovernanceError(
            f"Unknown organisation role: {current_role!r} -> {new_role!r}"
        )
    if current_role == new_role:
        return
    if current_role == "owner" and new_role != "owner" and owner_count <= 1:
        raise LastOwnerError(
            "An organisation must keep at least one owner. Promote someone else first."
        )


def assert_can_remove_member(*, role: str, owner_count: int) -> None:
    """Raise if removing this member would leave the organisation ownerless."""
    if role == "owner" and owner_count <= 1:
        raise LastOwnerError(
            "An organisation must keep at least one owner. Transfer ownership first."
        )


def assert_can_leave(*, role: str, owner_count: int) -> None:
    """Raise if the last owner tries to leave their own organisation."""
    assert_can_remove_member(role=role, owner_count=owner_count)


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


def assert_workspace_capacity(active_workspace_count: int) -> None:
    """Archived workspaces do not count towards the limit."""
    if active_workspace_count >= MAX_WORKSPACES_PER_ORGANIZATION:
        raise WorkspaceLimitError(
            f"An organisation can hold at most {MAX_WORKSPACES_PER_ORGANIZATION} "
            "workspaces. Archive one first."
        )


def assert_organization_capacity(owned_organization_count: int) -> None:
    if owned_organization_count >= MAX_ORGANIZATIONS_OWNED:
        raise OrganizationLimitError(
            f"A user can own at most {MAX_ORGANIZATIONS_OWNED} organisations."
        )


def assert_api_key_capacity(active_key_count: int) -> None:
    if active_key_count >= MAX_ACTIVE_API_KEYS_PER_ORGANIZATION:
        raise ApiKeyLimitError(
            f"An organisation can hold at most "
            f"{MAX_ACTIVE_API_KEYS_PER_ORGANIZATION} active API keys."
        )


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


def validate_invitation_grants(workspace_ids: Iterable[int]) -> list[int]:
    """Normalise an invitation's workspace grants.

    Deduplicates while preserving order, rejects an empty set and anything over
    the per-invite cap. Order is preserved so the stored grants read the way the
    inviter picked them.
    """
    seen: set[int] = set()
    ordered: list[int] = []
    for workspace_id in workspace_ids:
        if workspace_id in seen:
            continue
        seen.add(workspace_id)
        ordered.append(workspace_id)
    if not ordered:
        raise InvitationGrantError(
            "An invitation must grant access to at least one workspace."
        )
    if len(ordered) > MAX_WORKSPACES_PER_INVITE:
        raise InvitationGrantError(
            f"An invitation can grant at most {MAX_WORKSPACES_PER_INVITE} workspaces."
        )
    return ordered


# ---------------------------------------------------------------------------
# Default workspace and selection
# ---------------------------------------------------------------------------


def assert_single_default(*, default_workspace_ids: Sequence[int]) -> None:
    """Exactly one default workspace per organisation."""
    if len(default_workspace_ids) != 1:
        raise DefaultWorkspaceError(
            "An organisation must have exactly one default workspace."
        )


def assert_workspace_in_organization(
    *, workspace_organization_id: int, organization_id: int
) -> None:
    if workspace_organization_id != organization_id:
        raise WorkspaceSelectionError(
            "That workspace does not belong to the selected organisation."
        )


def next_workspace_after_removal(
    memberships: Sequence[Membership],
    *,
    removed_workspace_id: int,
    default_workspace_id: int | None,
) -> int | None:
    """Which workspace a user should land in after losing one.

    Prefers the organisation's default workspace, then the first remaining
    membership, and returns ``None`` when nothing is left — the caller must then
    clear the selection and surface it, rather than leaving a dangling id.
    """
    remaining = [m for m in memberships if m.workspace_id != removed_workspace_id]
    if not remaining:
        return None
    if default_workspace_id is not None and any(
        m.workspace_id == default_workspace_id for m in remaining
    ):
        return default_workspace_id
    return remaining[0].workspace_id


def default_workspace_provider_id(organization_id: int) -> str:
    """The provider id the migration assigns to an organisation's default workspace.

    Kept here as well as in the migration so tests can assert the two agree; the
    value must stay deterministic for that comparison to mean anything.
    """
    digest = hashlib.md5(f"default:{organization_id}".encode()).hexdigest()
    return f"ws_{digest}"
