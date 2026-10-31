"""Data access for workspaces, memberships and invitations.

All tenancy rules live in ``api/services/organization_governance.py``; this
module only moves rows. Each method that could break a rule asks the governance
module first, so a route cannot forget the check.
"""

from datetime import UTC, datetime, timedelta
from typing import Optional, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload

from api.db.base_client import BaseDBClient
from api.db.models import (
    APIKeyModel,
    InvitationWorkspaceGrantModel,
    OrganizationInvitationModel,
    OrganizationMembershipModel,
    OrganizationModel,
    UserModel,
    WorkspaceMembershipModel,
    WorkspaceModel,
)
from api.services import organization_governance as rules

INVITATION_TTL = timedelta(days=7)


class WorkspaceClient(BaseDBClient):
    # ------------------------------------------------------------------
    # Organisations
    # ------------------------------------------------------------------

    async def list_organizations_for_user(self, user_id: int) -> list[dict]:
        """Organisations the user belongs to, with their role and workspace count."""
        async with self.async_session() as session:
            result = await session.execute(
                select(OrganizationMembershipModel, OrganizationModel)
                .join(
                    OrganizationModel,
                    OrganizationModel.id == OrganizationMembershipModel.organization_id,
                )
                .where(OrganizationMembershipModel.user_id == user_id)
                .order_by(OrganizationModel.id)
            )
            rows = result.all()

            workspaces = await session.execute(
                select(WorkspaceModel.organization_id, func.count(WorkspaceModel.id))
                .where(WorkspaceModel.archived_at.is_(None))
                .group_by(WorkspaceModel.organization_id)
            )
            counts = dict(workspaces.all())

            return [
                {
                    "id": org.id,
                    "provider_id": org.provider_id,
                    "name": org.name,
                    "role": membership.role,
                    "workspace_count": counts.get(org.id, 0),
                }
                for membership, org in rows
            ]

    async def count_owned_organizations(self, user_id: int) -> int:
        async with self.async_session() as session:
            result = await session.execute(
                select(func.count(OrganizationMembershipModel.id)).where(
                    OrganizationMembershipModel.user_id == user_id,
                    OrganizationMembershipModel.role == "owner",
                )
            )
            return int(result.scalar() or 0)

    async def create_organization(
        self, *, provider_id: str, name: str | None, owner_user_id: int
    ) -> OrganizationModel:
        """Create an organisation, its default workspace, and the owner membership.

        A new organisation gets no credits and triggers no paid bootstrap, which
        is what stops self-serve creation from being a free-resource loophole.
        """
        rules.assert_organization_capacity(
            await self.count_owned_organizations(owner_user_id)
        )
        async with self.async_session() as session:
            org = OrganizationModel(provider_id=provider_id, name=name)
            session.add(org)
            await session.flush()

            workspace = WorkspaceModel(
                organization_id=org.id,
                provider_id=rules.default_workspace_provider_id(org.id),
                name="Default",
                is_default=True,
                created_by=owner_user_id,
            )
            session.add(workspace)
            await session.flush()

            session.add(
                OrganizationMembershipModel(
                    user_id=owner_user_id, organization_id=org.id, role="owner"
                )
            )
            session.add(
                WorkspaceMembershipModel(
                    user_id=owner_user_id, workspace_id=workspace.id, role="admin"
                )
            )
            await session.commit()
            await session.refresh(org)
            return org

    async def rename_organization(self, organization_id: int, name: str) -> None:
        async with self.async_session() as session:
            await session.execute(
                update(OrganizationModel)
                .where(OrganizationModel.id == organization_id)
                .values(name=name)
            )
            await session.commit()

    async def delete_organization(self, organization_id: int) -> None:
        async with self.async_session() as session:
            org = await session.get(OrganizationModel, organization_id)
            if org is not None:
                await session.delete(org)
                await session.commit()

    # ------------------------------------------------------------------
    # Organisation members
    # ------------------------------------------------------------------

    async def get_org_membership(
        self, user_id: int, organization_id: int
    ) -> Optional[OrganizationMembershipModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(OrganizationMembershipModel).where(
                    OrganizationMembershipModel.user_id == user_id,
                    OrganizationMembershipModel.organization_id == organization_id,
                )
            )
            return result.scalars().first()

    async def count_org_owners(self, organization_id: int) -> int:
        async with self.async_session() as session:
            result = await session.execute(
                select(func.count(OrganizationMembershipModel.id)).where(
                    OrganizationMembershipModel.organization_id == organization_id,
                    OrganizationMembershipModel.role == "owner",
                )
            )
            return int(result.scalar() or 0)

    async def list_org_members(self, organization_id: int) -> list[dict]:
        async with self.async_session() as session:
            result = await session.execute(
                select(OrganizationMembershipModel, UserModel)
                .join(UserModel, UserModel.id == OrganizationMembershipModel.user_id)
                .where(OrganizationMembershipModel.organization_id == organization_id)
                .order_by(OrganizationMembershipModel.created_at)
            )
            members = [
                {
                    "user_id": user.id,
                    "email": user.email,
                    "role": membership.role,
                    "status": "active",
                    "joined_at": membership.created_at,
                    "workspaces": [],
                }
                for membership, user in result.all()
            ]

            grants = await session.execute(
                select(
                    WorkspaceMembershipModel.user_id,
                    WorkspaceMembershipModel.workspace_id,
                    WorkspaceMembershipModel.role,
                )
                .join(
                    WorkspaceModel,
                    WorkspaceModel.id == WorkspaceMembershipModel.workspace_id,
                )
                .where(WorkspaceModel.organization_id == organization_id)
            )
            by_user: dict[int, list[dict]] = {}
            for user_id, workspace_id, role in grants.all():
                by_user.setdefault(user_id, []).append(
                    {"workspace_id": workspace_id, "role": role}
                )
            for member in members:
                member["workspaces"] = by_user.get(member["user_id"], [])
            return members

    async def set_org_role(self, user_id: int, organization_id: int, role: str) -> None:
        membership = await self.get_org_membership(user_id, organization_id)
        if membership is None:
            raise rules.GovernanceError(
                "That user is not a member of this organisation."
            )
        rules.assert_can_change_organization_role(
            current_role=membership.role,
            new_role=role,
            owner_count=await self.count_org_owners(organization_id),
        )
        async with self.async_session() as session:
            await session.execute(
                update(OrganizationMembershipModel)
                .where(
                    OrganizationMembershipModel.user_id == user_id,
                    OrganizationMembershipModel.organization_id == organization_id,
                )
                .values(role=role)
            )
            await session.commit()

    async def remove_org_member(self, user_id: int, organization_id: int) -> None:
        membership = await self.get_org_membership(user_id, organization_id)
        if membership is None:
            return
        rules.assert_can_remove_member(
            role=membership.role,
            owner_count=await self.count_org_owners(organization_id),
        )
        async with self.async_session() as session:
            await session.execute(
                OrganizationMembershipModel.__table__.delete().where(
                    OrganizationMembershipModel.user_id == user_id,
                    OrganizationMembershipModel.organization_id == organization_id,
                )
            )
            # Workspace rows for this user go too: access to a workspace without
            # organisation membership would be unreachable and confusing.
            await session.execute(
                WorkspaceMembershipModel.__table__.delete().where(
                    WorkspaceMembershipModel.user_id == user_id,
                    WorkspaceMembershipModel.workspace_id.in_(
                        select(WorkspaceModel.id).where(
                            WorkspaceModel.organization_id == organization_id
                        )
                    ),
                )
            )
            await session.commit()

    # ------------------------------------------------------------------
    # Workspaces
    # ------------------------------------------------------------------

    async def count_active_workspaces(self, organization_id: int) -> int:
        async with self.async_session() as session:
            result = await session.execute(
                select(func.count(WorkspaceModel.id)).where(
                    WorkspaceModel.organization_id == organization_id,
                    WorkspaceModel.archived_at.is_(None),
                )
            )
            return int(result.scalar() or 0)

    async def list_workspaces(
        self, organization_id: int, *, include_archived: bool = False
    ) -> list[WorkspaceModel]:
        async with self.async_session() as session:
            stmt = select(WorkspaceModel).where(
                WorkspaceModel.organization_id == organization_id
            )
            if not include_archived:
                stmt = stmt.where(WorkspaceModel.archived_at.is_(None))
            result = await session.execute(stmt.order_by(WorkspaceModel.id))
            return list(result.scalars().all())

    async def get_workspace(self, workspace_id: int) -> Optional[WorkspaceModel]:
        async with self.async_session() as session:
            return await session.get(WorkspaceModel, workspace_id)

    async def get_default_workspace(
        self, organization_id: int
    ) -> Optional[WorkspaceModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkspaceModel).where(
                    WorkspaceModel.organization_id == organization_id,
                    WorkspaceModel.is_default.is_(True),
                    WorkspaceModel.archived_at.is_(None),
                )
            )
            return result.scalars().first()

    async def create_workspace(
        self, *, organization_id: int, name: str, created_by: int
    ) -> WorkspaceModel:
        rules.assert_workspace_capacity(
            await self.count_active_workspaces(organization_id)
        )
        async with self.async_session() as session:
            workspace = WorkspaceModel(
                organization_id=organization_id,
                provider_id=f"ws_{__import__('uuid').uuid4().hex}",
                name=name,
                is_default=False,
                created_by=created_by,
            )
            session.add(workspace)
            await session.flush()
            # The creator needs access to what they just made.
            session.add(
                WorkspaceMembershipModel(
                    user_id=created_by, workspace_id=workspace.id, role="admin"
                )
            )
            await session.commit()
            await session.refresh(workspace)
            return workspace

    async def archive_workspace(self, workspace_id: int) -> None:
        """Soft-delete a workspace and revoke the API keys that live in it.

        Keys belong to the workspace, so they have no meaning once it is gone.
        Repointing them at another workspace would silently change what a
        customer's traffic is attributed to.
        """
        workspace = await self.get_workspace(workspace_id)
        if workspace is None:
            return
        if workspace.is_default:
            raise rules.DefaultWorkspaceError(
                "The default workspace cannot be deleted. Make another workspace "
                "the default first."
            )
        async with self.async_session() as session:
            await session.execute(
                update(APIKeyModel)
                .where(APIKeyModel.workspace_id == workspace_id)
                .values(is_active=False, archived_at=datetime.now(UTC))
            )
            await session.execute(
                update(WorkspaceModel)
                .where(WorkspaceModel.id == workspace_id)
                .values(archived_at=datetime.now(UTC))
            )
            await session.commit()

    async def list_workspace_api_keys(self, workspace_id: int) -> list[dict]:
        """Used by the deletion confirmation so the consequence is visible."""
        async with self.async_session() as session:
            result = await session.execute(
                select(APIKeyModel).where(
                    APIKeyModel.workspace_id == workspace_id,
                    APIKeyModel.is_active.is_(True),
                )
            )
            return [
                {"id": key.id, "name": key.name, "prefix": key.key_prefix}
                for key in result.scalars().all()
            ]

    # ------------------------------------------------------------------
    # Workspace members
    # ------------------------------------------------------------------

    async def get_workspace_membership(
        self, user_id: int, workspace_id: int
    ) -> Optional[WorkspaceMembershipModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkspaceMembershipModel).where(
                    WorkspaceMembershipModel.user_id == user_id,
                    WorkspaceMembershipModel.workspace_id == workspace_id,
                )
            )
            return result.scalars().first()

    async def list_workspace_members(self, workspace_id: int) -> list[dict]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkspaceMembershipModel, UserModel)
                .join(UserModel, UserModel.id == WorkspaceMembershipModel.user_id)
                .where(WorkspaceMembershipModel.workspace_id == workspace_id)
                .order_by(WorkspaceMembershipModel.created_at)
            )
            return [
                {
                    "user_id": user.id,
                    "email": user.email,
                    "role": membership.role,
                    "granted_at": membership.created_at,
                }
                for membership, user in result.all()
            ]

    async def set_workspace_role(
        self, user_id: int, workspace_id: int, role: str
    ) -> None:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkspaceMembershipModel).where(
                    WorkspaceMembershipModel.user_id == user_id,
                    WorkspaceMembershipModel.workspace_id == workspace_id,
                )
            )
            membership = result.scalars().first()
            if membership is None:
                session.add(
                    WorkspaceMembershipModel(
                        user_id=user_id, workspace_id=workspace_id, role=role
                    )
                )
            else:
                membership.role = role
            await session.commit()

    async def remove_workspace_member(self, user_id: int, workspace_id: int) -> None:
        async with self.async_session() as session:
            await session.execute(
                WorkspaceMembershipModel.__table__.delete().where(
                    WorkspaceMembershipModel.user_id == user_id,
                    WorkspaceMembershipModel.workspace_id == workspace_id,
                )
            )
            await session.commit()

    # ------------------------------------------------------------------
    # Invitations
    # ------------------------------------------------------------------

    async def create_invitation(
        self,
        *,
        organization_id: int,
        email: str,
        workspace_grants: Sequence[tuple[int, str]],
        invited_by: int,
        token_hash: str,
    ) -> OrganizationInvitationModel:
        grants = rules.validate_invitation_grants([wid for wid, _ in workspace_grants])
        roles = {wid: role for wid, role in workspace_grants}
        async with self.async_session() as session:
            invitation = OrganizationInvitationModel(
                organization_id=organization_id,
                email=email,
                role="member",
                token_hash=token_hash,
                invited_by=invited_by,
                expires_at=datetime.now(UTC) + INVITATION_TTL,
            )
            session.add(invitation)
            await session.flush()
            for workspace_id in grants:
                session.add(
                    InvitationWorkspaceGrantModel(
                        invitation_id=invitation.id,
                        workspace_id=workspace_id,
                        role=roles.get(workspace_id, "editor"),
                    )
                )
            await session.commit()
            await session.refresh(invitation)
            return invitation

    async def list_invitations(self, organization_id: int) -> list[dict]:
        async with self.async_session() as session:
            result = await session.execute(
                select(OrganizationInvitationModel)
                .options(selectinload(OrganizationInvitationModel.grants))
                .where(
                    OrganizationInvitationModel.organization_id == organization_id,
                    OrganizationInvitationModel.accepted_at.is_(None),
                    OrganizationInvitationModel.revoked_at.is_(None),
                )
                .order_by(OrganizationInvitationModel.created_at.desc())
            )
            return [
                {
                    "id": inv.id,
                    "email": inv.email,
                    "role": inv.role,
                    "status": "pending",
                    "created_at": inv.created_at,
                    "expires_at": inv.expires_at,
                    "workspaces": [
                        {"workspace_id": g.workspace_id, "role": g.role}
                        for g in inv.grants
                    ],
                }
                for inv in result.scalars().all()
            ]

    async def revoke_invitation(self, organization_id: int, invitation_id: int) -> None:
        async with self.async_session() as session:
            await session.execute(
                update(OrganizationInvitationModel)
                .where(
                    OrganizationInvitationModel.id == invitation_id,
                    OrganizationInvitationModel.organization_id == organization_id,
                )
                .values(revoked_at=datetime.now(UTC))
            )
            await session.commit()

    async def get_invitation_by_token_hash(
        self, token_hash: str
    ) -> Optional[OrganizationInvitationModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(OrganizationInvitationModel)
                .options(selectinload(OrganizationInvitationModel.grants))
                .where(OrganizationInvitationModel.token_hash == token_hash)
            )
            return result.scalars().first()

    async def accept_invitation(
        self, invitation: OrganizationInvitationModel, user_id: int
    ) -> None:
        """Turn a pending invitation into memberships for the accepting user."""
        now = datetime.now(UTC)
        async with self.async_session() as session:
            existing = await session.execute(
                select(OrganizationMembershipModel).where(
                    OrganizationMembershipModel.user_id == user_id,
                    OrganizationMembershipModel.organization_id
                    == invitation.organization_id,
                )
            )
            if existing.scalars().first() is None:
                session.add(
                    OrganizationMembershipModel(
                        user_id=user_id,
                        organization_id=invitation.organization_id,
                        role=invitation.role,
                        invited_by=invitation.invited_by,
                    )
                )
            for grant in invitation.grants:
                found = await session.execute(
                    select(WorkspaceMembershipModel).where(
                        WorkspaceMembershipModel.user_id == user_id,
                        WorkspaceMembershipModel.workspace_id == grant.workspace_id,
                    )
                )
                membership = found.scalars().first()
                if membership is None:
                    session.add(
                        WorkspaceMembershipModel(
                            user_id=user_id,
                            workspace_id=grant.workspace_id,
                            role=grant.role,
                            granted_by=invitation.invited_by,
                        )
                    )
            await session.execute(
                update(OrganizationInvitationModel)
                .where(OrganizationInvitationModel.id == invitation.id)
                .values(accepted_at=now, accepted_by=user_id)
            )
            await session.commit()

    async def select_workspace(self, user_id: int, workspace: WorkspaceModel) -> None:
        async with self.async_session() as session:
            await session.execute(
                update(UserModel)
                .where(UserModel.id == user_id)
                .values(
                    selected_organization_id=workspace.organization_id,
                    selected_workspace_id=workspace.id,
                )
            )
            await session.commit()


workspace_client = WorkspaceClient()
