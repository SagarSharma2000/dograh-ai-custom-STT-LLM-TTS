"""Organisation, workspace, member and invitation endpoints.

Paths mirror the design document: governance at ``/organizations/{id}/...``,
workspace work at ``/workspaces/{id}/...``. Every handler takes its access check
as a dependency, so a missing check is visible in the signature rather than
buried in the body.
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field

from api.db.models import UserModel
from api.db.workspace_client import workspace_client
from api.services import organization_governance as rules
from api.services.auth.authorization import (
    OrgAccess,
    WorkspaceAccess,
    require_org_role,
    require_workspace_role,
)
from api.services.auth.depends import get_user

org_router = APIRouter(prefix="/organizations", tags=["organizations"])
workspace_router = APIRouter(prefix="/workspaces", tags=["workspaces"])

GOVERNANCE_STATUS = {
    "last_owner": status.HTTP_409_CONFLICT,
    "workspace_limit_reached": status.HTTP_409_CONFLICT,
    "organization_limit_reached": status.HTTP_409_CONFLICT,
    "api_key_limit_reached": status.HTTP_409_CONFLICT,
    "invalid_invitation_grants": status.HTTP_422_UNPROCESSABLE_ENTITY,
    "invalid_workspace_selection": status.HTTP_422_UNPROCESSABLE_ENTITY,
    "invalid_default_workspace": status.HTTP_409_CONFLICT,
}


def _http(error: rules.GovernanceError) -> HTTPException:
    return HTTPException(
        status_code=GOVERNANCE_STATUS.get(error.code, status.HTTP_400_BAD_REQUEST),
        detail={"code": error.code, "message": error.message},
    )


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class OrganizationSummary(BaseModel):
    id: int
    provider_id: str
    name: str | None
    role: str
    workspace_count: int


class CreateOrganizationRequest(BaseModel):
    name: str | None = Field(default=None, max_length=64)


class RenameOrganizationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class MemberSummary(BaseModel):
    user_id: int
    email: str | None
    role: str
    status: str
    joined_at: datetime | None
    workspaces: list[dict]


class ChangeOrgRoleRequest(BaseModel):
    role: str = Field(pattern="^(owner|member)$")


class WorkspaceSummary(BaseModel):
    id: int
    provider_id: str
    name: str
    is_default: bool
    created_at: datetime | None


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class WorkspaceGrant(BaseModel):
    workspace_id: int
    role: str = Field(default="editor", pattern="^(admin|editor|viewer)$")


class CreateInvitationRequest(BaseModel):
    email: EmailStr
    workspaces: list[WorkspaceGrant] = Field(min_length=1)


class InvitationSummary(BaseModel):
    id: int
    email: str
    role: str
    status: str
    created_at: datetime | None
    expires_at: datetime | None
    workspaces: list[dict]
    invite_token: str | None = None


class AcceptInvitationRequest(BaseModel):
    token: str = Field(min_length=1)


class WorkspaceMemberSummary(BaseModel):
    user_id: int
    email: str | None
    role: str
    granted_at: datetime | None


class ChangeWorkspaceRoleRequest(BaseModel):
    role: str = Field(pattern="^(admin|editor|viewer)$")


# ---------------------------------------------------------------------------
# Organisations
# ---------------------------------------------------------------------------


@org_router.get("", response_model=list[OrganizationSummary])
async def list_organizations(user: UserModel = Depends(get_user)):
    return await workspace_client.list_organizations_for_user(user.id)


@org_router.post(
    "", response_model=OrganizationSummary, status_code=status.HTTP_201_CREATED
)
async def create_organization(
    payload: CreateOrganizationRequest, user: UserModel = Depends(get_user)
):
    """Self-serve creation, capped at 100 owned organisations.

    A new organisation starts with no credits and triggers no paid bootstrap, so
    creation cannot be used to mint free provisioning.
    """
    try:
        org = await workspace_client.create_organization(
            provider_id=f"org_{uuid.uuid4().hex}",
            name=payload.name,
            owner_user_id=user.id,
        )
    except rules.GovernanceError as error:
        raise _http(error) from error
    return {
        "id": org.id,
        "provider_id": org.provider_id,
        "name": org.name,
        "role": "owner",
        "workspace_count": 1,
    }


@org_router.patch("/{organization_id}", status_code=status.HTTP_204_NO_CONTENT)
async def rename_organization(
    payload: RenameOrganizationRequest,
    access: OrgAccess = Depends(require_org_role("owner")),
):
    await workspace_client.rename_organization(access.organization_id, payload.name)


@org_router.delete("/{organization_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_organization(access: OrgAccess = Depends(require_org_role("owner"))):
    await workspace_client.delete_organization(access.organization_id)


@org_router.post("/{organization_id}/select", status_code=status.HTTP_204_NO_CONTENT)
async def select_organization(
    access: OrgAccess = Depends(require_org_role("member")),
    user: UserModel = Depends(get_user),
):
    """Switch the caller's current organisation to its default workspace."""
    workspace = await workspace_client.get_default_workspace(access.organization_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "invalid_default_workspace",
                "message": "Organisation has no default workspace.",
            },
        )
    await workspace_client.select_workspace(user.id, workspace)


# ---------------------------------------------------------------------------
# Organisation members
# ---------------------------------------------------------------------------


@org_router.get("/{organization_id}/members", response_model=list[MemberSummary])
async def list_members(access: OrgAccess = Depends(require_org_role("member"))):
    return await workspace_client.list_org_members(access.organization_id)


@org_router.patch(
    "/{organization_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def change_member_role(
    user_id: int,
    payload: ChangeOrgRoleRequest,
    access: OrgAccess = Depends(require_org_role("owner")),
):
    try:
        await workspace_client.set_org_role(
            user_id, access.organization_id, payload.role
        )
    except rules.GovernanceError as error:
        raise _http(error) from error


@org_router.delete(
    "/{organization_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_member(
    user_id: int, access: OrgAccess = Depends(require_org_role("owner"))
):
    try:
        await workspace_client.remove_org_member(user_id, access.organization_id)
    except rules.GovernanceError as error:
        raise _http(error) from error


@org_router.post("/{organization_id}/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_organization(
    access: OrgAccess = Depends(require_org_role("member")),
):
    """Leave an organisation. The last owner cannot, by rule."""
    membership = await workspace_client.get_org_membership(
        access.user.id, access.organization_id
    )
    if membership is None:
        return
    try:
        rules.assert_can_leave(
            role=membership.role,
            owner_count=await workspace_client.count_org_owners(access.organization_id),
        )
    except rules.GovernanceError as error:
        raise _http(error) from error
    await workspace_client.remove_org_member(access.user.id, access.organization_id)


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


@org_router.get(
    "/{organization_id}/invitations", response_model=list[InvitationSummary]
)
async def list_invitations(access: OrgAccess = Depends(require_org_role("owner"))):
    return await workspace_client.list_invitations(access.organization_id)


@org_router.post(
    "/{organization_id}/invitations",
    response_model=InvitationSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation(
    payload: CreateInvitationRequest,
    access: OrgAccess = Depends(require_org_role("owner")),
):
    """Invite someone to the organisation with workspace grants.

    Invitees always join as members with the workspace roles chosen here, which
    is what the reference flow does: the invite dialog offers no organisation
    role. Promoting to owner is a separate action afterwards.

    Email delivery is not wired yet — no transactional mail path exists in this
    repository — so the token is returned to the inviter to pass on. Once a
    mailer exists, the token belongs in the email only.
    """
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    try:
        invitation = await workspace_client.create_invitation(
            organization_id=access.organization_id,
            email=str(payload.email),
            workspace_grants=[(g.workspace_id, g.role) for g in payload.workspaces],
            invited_by=access.user.id,
            token_hash=token_hash,
        )
    except rules.GovernanceError as error:
        raise _http(error) from error

    return {
        "id": invitation.id,
        "email": invitation.email,
        "role": invitation.role,
        "status": "pending",
        "created_at": invitation.created_at,
        "expires_at": invitation.expires_at,
        "workspaces": [
            {"workspace_id": g.workspace_id, "role": g.role} for g in payload.workspaces
        ],
        "invite_token": token,
    }


@org_router.delete(
    "/{organization_id}/invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_invitation(
    invitation_id: int, access: OrgAccess = Depends(require_org_role("owner"))
):
    await workspace_client.revoke_invitation(access.organization_id, invitation_id)


@org_router.post("/invitations/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_invitation(
    payload: AcceptInvitationRequest, user: UserModel = Depends(get_user)
):
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    invitation = await workspace_client.get_invitation_by_token_hash(token_hash)
    if invitation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found"
        )
    if invitation.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE, detail="Invitation was revoked"
        )
    if invitation.accepted_at is not None:
        return
    if invitation.expires_at is not None and invitation.expires_at < datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_410_GONE, detail="Invitation has expired"
        )
    if (user.email or "").lower() != invitation.email.lower():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This invitation was sent to a different email address.",
        )
    await workspace_client.accept_invitation(invitation, user.id)


# ---------------------------------------------------------------------------
# Workspaces
# ---------------------------------------------------------------------------


@org_router.get("/{organization_id}/workspaces", response_model=list[WorkspaceSummary])
async def list_workspaces(access: OrgAccess = Depends(require_org_role("member"))):
    workspaces = await workspace_client.list_workspaces(access.organization_id)
    if access.role == "owner" or access.is_superuser:
        return workspaces
    # Members see only the workspaces they were granted.
    visible = []
    for workspace in workspaces:
        membership = await workspace_client.get_workspace_membership(
            access.user.id, workspace.id
        )
        if membership is not None:
            visible.append(workspace)
    return visible


@org_router.post(
    "/{organization_id}/workspaces",
    response_model=WorkspaceSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_workspace(
    payload: CreateWorkspaceRequest,
    access: OrgAccess = Depends(require_org_role("owner")),
):
    try:
        workspace = await workspace_client.create_workspace(
            organization_id=access.organization_id,
            name=payload.name,
            created_by=access.user.id,
        )
    except rules.GovernanceError as error:
        raise _http(error) from error
    return workspace


@workspace_router.get("/{workspace_id}", response_model=WorkspaceSummary)
async def get_workspace(
    access: WorkspaceAccess = Depends(require_workspace_role("viewer")),
):
    return access.workspace


@workspace_router.post("/{workspace_id}/select", status_code=status.HTTP_204_NO_CONTENT)
async def select_workspace(
    access: WorkspaceAccess = Depends(require_workspace_role("viewer")),
):
    await workspace_client.select_workspace(access.user.id, access.workspace)


@workspace_router.get("/{workspace_id}/api-keys")
async def list_workspace_api_keys(
    access: WorkspaceAccess = Depends(require_workspace_role("editor")),
):
    """The keys that would be revoked by deleting this workspace."""
    return await workspace_client.list_workspace_api_keys(access.workspace.id)


@workspace_router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    access: WorkspaceAccess = Depends(require_workspace_role("admin")),
):
    try:
        await workspace_client.archive_workspace(access.workspace.id)
    except rules.GovernanceError as error:
        raise _http(error) from error


@workspace_router.get(
    "/{workspace_id}/members", response_model=list[WorkspaceMemberSummary]
)
async def list_workspace_members(
    access: WorkspaceAccess = Depends(require_workspace_role("admin")),
):
    return await workspace_client.list_workspace_members(access.workspace.id)


@workspace_router.patch(
    "/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def change_workspace_member_role(
    user_id: int,
    payload: ChangeWorkspaceRoleRequest,
    access: WorkspaceAccess = Depends(require_workspace_role("admin")),
):
    await workspace_client.set_workspace_role(
        user_id, access.workspace.id, payload.role
    )


@workspace_router.delete(
    "/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_workspace_member(
    user_id: int, access: WorkspaceAccess = Depends(require_workspace_role("admin"))
):
    await workspace_client.remove_workspace_member(user_id, access.workspace.id)
