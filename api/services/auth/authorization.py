"""Role-based access control for organisations and workspaces.

Two dependencies, and nothing else decides access:

* ``require_org_role("owner")`` for governance — members, invitations,
  workspace creation, rename, delete.
* ``require_workspace_role("editor")`` for work inside a workspace — API keys,
  configuration, workflows.

The rules themselves (who outranks whom, the owner-is-admin-everywhere rule)
live in ``api/services/organization_governance.py``; this module only resolves
the caller's rows and turns a refusal into a 403.
"""

from dataclasses import dataclass
from typing import Callable

from fastapi import Depends, HTTPException, status

from api.db.models import UserModel, WorkspaceModel
from api.db.workspace_client import workspace_client
from api.services import organization_governance as rules
from api.services.auth.depends import get_user


@dataclass(frozen=True)
class OrgAccess:
    user: UserModel
    organization_id: int
    role: str | None
    is_superuser: bool


@dataclass(frozen=True)
class WorkspaceAccess:
    user: UserModel
    workspace: WorkspaceModel
    role: str
    organization_id: int
    organization_role: str | None
    is_superuser: bool


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def require_org_role(minimum: str) -> Callable:
    """Dependency factory: the caller must hold at least ``minimum`` in the org."""

    async def dependency(
        organization_id: int, user: UserModel = Depends(get_user)
    ) -> OrgAccess:
        membership = await workspace_client.get_org_membership(user.id, organization_id)
        role = membership.role if membership else None
        if user.is_superuser:
            return OrgAccess(user, organization_id, role, True)
        if not rules.has_organization_role(role, minimum):
            raise _forbidden(
                "Only organisation owners can do that."
                if minimum == "owner"
                else "You do not have access to this organisation."
            )
        return OrgAccess(user, organization_id, role, False)

    return dependency


def require_workspace_role(minimum: str) -> Callable:
    """Dependency factory: the caller must hold at least ``minimum`` in the workspace."""

    async def dependency(
        workspace_id: int, user: UserModel = Depends(get_user)
    ) -> WorkspaceAccess:
        workspace = await workspace_client.get_workspace(workspace_id)
        if workspace is None or workspace.archived_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found"
            )

        workspace_membership = await workspace_client.get_workspace_membership(
            user.id, workspace_id
        )
        org_membership = await workspace_client.get_org_membership(
            user.id, workspace.organization_id
        )
        organization_role = org_membership.role if org_membership else None
        effective = rules.effective_workspace_role(
            organization_role,
            workspace_membership.role if workspace_membership else None,
        )
        if user.is_superuser:
            effective = "admin"

        if effective is None or not rules.has_workspace_role(
            organization_role,
            workspace_membership.role if workspace_membership else None,
            minimum,
        ):
            if not user.is_superuser:
                raise _forbidden(
                    "You do not have access to this workspace."
                    if effective is None
                    else "You do not have permission to change this workspace."
                )

        return WorkspaceAccess(
            user=user,
            workspace=workspace,
            role=effective or "admin",
            organization_id=workspace.organization_id,
            organization_role=organization_role,
            is_superuser=user.is_superuser,
        )

    return dependency
