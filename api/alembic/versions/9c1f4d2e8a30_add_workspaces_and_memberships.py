"""add workspaces, memberships and invitations

Revision ID: 9c1f4d2e8a30
Revises: d6a83e2b19f0
Create Date: 2026-11-01 00:00:00.000000

Phase P0 of the multi-tenancy work. Introduces the workspace layer that sits
between an organisation and its API keys, role-bearing memberships at both
levels, and organisation-level invitations carrying workspace grants.

Every column added here is nullable and backfilled inside the same migration.
The NOT NULL constraints deliberately land in a follow-up migration, once the
write paths populate the value: adding a NOT NULL column that nothing sets would
break API-key creation, telephony setup and call recording between releases.

Backfill policy for existing memberships, per the design document: in each
organisation the oldest member becomes the owner and everyone else becomes a
member. ``users.id`` is monotonic, so the lowest id is the earliest account —
the association table carries no timestamp of its own. Owners are also inserted
as workspace admins, matching the rule that an organisation owner is admin on
every workspace without an explicit grant.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "9c1f4d2e8a30"
down_revision = "d6a83e2b19f0"
branch_labels = None
depends_on = None

ORG_ROLE = "organization_membership_role"
WS_ROLE = "workspace_membership_role"


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "workspaces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_workspaces_id", "workspaces", ["id"])
    op.create_index("ix_workspaces_organization_id", "workspaces", ["organization_id"])
    op.create_index(
        "ix_workspaces_provider_id", "workspaces", ["provider_id"], unique=True
    )
    op.create_index(
        "uq_workspaces_org_name_active",
        "workspaces",
        ["organization_id", "name"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_index(
        "uq_workspaces_default",
        "workspaces",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("is_default AND archived_at IS NULL"),
    )

    # The two role types are created once, explicitly. ``create_type=False`` on
    # the column types below is what stops create_table from emitting a second
    # CREATE TYPE, which fails with DuplicateObject -- and it only works on
    # postgresql.ENUM, not on the generic sa.Enum.
    postgresql.ENUM("owner", "member", name=ORG_ROLE).create(bind, checkfirst=True)
    postgresql.ENUM("admin", "editor", "viewer", name=WS_ROLE).create(
        bind, checkfirst=True
    )
    org_role = postgresql.ENUM("owner", "member", name=ORG_ROLE, create_type=False)
    ws_role = postgresql.ENUM(
        "admin", "editor", "viewer", name=WS_ROLE, create_type=False
    )

    op.create_table(
        "organization_memberships",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role",
            org_role,
            nullable=False,
            server_default=sa.text("'member'"),
        ),
        sa.Column("invited_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "user_id", "organization_id", name="uq_organization_memberships_user_org"
        ),
    )
    op.create_index(
        "ix_organization_memberships_id", "organization_memberships", ["id"]
    )
    op.create_index(
        "ix_organization_memberships_org_role",
        "organization_memberships",
        ["organization_id", "role"],
    )

    op.create_table(
        "workspace_memberships",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id",
            sa.Integer(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role",
            ws_role,
            nullable=False,
            server_default=sa.text("'editor'"),
        ),
        sa.Column("granted_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "user_id", "workspace_id", name="uq_workspace_memberships_user_ws"
        ),
    )
    op.create_index("ix_workspace_memberships_id", "workspace_memberships", ["id"])
    op.create_index(
        "ix_workspace_memberships_workspace", "workspace_memberships", ["workspace_id"]
    )

    op.create_table(
        "organization_invitations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column(
            "role",
            org_role,
            nullable=False,
            server_default=sa.text("'member'"),
        ),
        sa.Column("token_hash", sa.String(128), nullable=False, unique=True),
        sa.Column("invited_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "accepted_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "uq_organization_invitations_live_email",
        "organization_invitations",
        ["organization_id", sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )
    op.create_index(
        "ix_organization_invitations_id", "organization_invitations", ["id"]
    )
    op.create_index(
        "ix_organization_invitations_org",
        "organization_invitations",
        ["organization_id"],
    )

    op.create_table(
        "invitation_workspace_grants",
        sa.Column(
            "invitation_id",
            sa.Integer(),
            sa.ForeignKey("organization_invitations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "workspace_id",
            sa.Integer(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "role",
            ws_role,
            nullable=False,
            server_default=sa.text("'editor'"),
        ),
    )

    # --- new columns on existing tables ---------------------------------
    op.add_column(
        "users", sa.Column("selected_workspace_id", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "fk_users_selected_workspace_id",
        "users",
        "workspaces",
        ["selected_workspace_id"],
        ["id"],
    )

    for table in (
        "api_keys",
        "telephony_configurations",
        "telephony_phone_numbers",
        "workflow_runs",
        "campaigns",
    ):
        op.add_column(table, sa.Column("workspace_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_workspace_id",
            table,
            "workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])

    # --- backfill -------------------------------------------------------
    # One default workspace per organisation. provider_id is derived from the
    # organisation id so the migration is idempotent and needs no random source.
    op.execute(
        """
        INSERT INTO workspaces (organization_id, provider_id, name, is_default, created_at)
        SELECT o.id, 'ws_' || md5('default:' || o.id::text), 'Default', true, now()
        FROM organizations o
        """
    )

    # Oldest member of each organisation becomes owner; everyone else a member.
    op.execute(
        """
        INSERT INTO organization_memberships (user_id, organization_id, role, created_at)
        SELECT ou.user_id,
               ou.organization_id,
               (CASE WHEN ou.user_id = firsts.first_user THEN 'owner'
                     ELSE 'member' END)::organization_membership_role,
               now()
        FROM organization_users ou
        JOIN (
            SELECT organization_id, MIN(user_id) AS first_user
            FROM organization_users
            GROUP BY organization_id
        ) firsts ON firsts.organization_id = ou.organization_id
        """
    )

    # Every member of the organisation gets the default workspace: owners as
    # admins, members as editors.
    op.execute(
        """
        INSERT INTO workspace_memberships (user_id, workspace_id, role, created_at)
        SELECT om.user_id,
               w.id,
               (CASE WHEN om.role = 'owner' THEN 'admin'
                     ELSE 'editor' END)::workspace_membership_role,
               now()
        FROM organization_memberships om
        JOIN workspaces w
          ON w.organization_id = om.organization_id AND w.is_default
        """
    )

    for table, org_column in (
        ("api_keys", "organization_id"),
        ("telephony_configurations", "organization_id"),
        ("telephony_phone_numbers", "organization_id"),
        ("campaigns", "organization_id"),
    ):
        op.execute(
            f"""
            UPDATE {table} t
            SET workspace_id = w.id
            FROM workspaces w
            WHERE w.organization_id = t.{org_column} AND w.is_default
            """
        )

    # Runs reach their organisation through their workflow.
    op.execute(
        """
        UPDATE workflow_runs r
        SET workspace_id = w.id
        FROM workflows wf
        JOIN workspaces w
          ON w.organization_id = wf.organization_id AND w.is_default
        WHERE r.workflow_id = wf.id
        """
    )

    # Keep the selected workspace consistent with the selected organisation.
    op.execute(
        """
        UPDATE users u
        SET selected_workspace_id = w.id
        FROM workspaces w
        WHERE w.organization_id = u.selected_organization_id AND w.is_default
        """
    )


def downgrade() -> None:
    for table in (
        "campaigns",
        "workflow_runs",
        "telephony_phone_numbers",
        "telephony_configurations",
        "api_keys",
    ):
        op.drop_index(f"ix_{table}_workspace_id", table_name=table)
        op.drop_constraint(f"fk_{table}_workspace_id", table, type_="foreignkey")
        op.drop_column(table, "workspace_id")

    op.drop_constraint("fk_users_selected_workspace_id", "users", type_="foreignkey")
    op.drop_column("users", "selected_workspace_id")

    op.drop_table("invitation_workspace_grants")
    op.drop_index(
        "ix_organization_invitations_org", table_name="organization_invitations"
    )
    op.drop_index(
        "uq_organization_invitations_live_email", table_name="organization_invitations"
    )
    op.drop_table("organization_invitations")
    op.drop_index(
        "ix_workspace_memberships_workspace", table_name="workspace_memberships"
    )
    op.drop_table("workspace_memberships")
    op.drop_index(
        "ix_organization_memberships_org_role", table_name="organization_memberships"
    )
    op.drop_table("organization_memberships")

    op.drop_index("uq_workspaces_default", table_name="workspaces")
    op.drop_index("uq_workspaces_org_name_active", table_name="workspaces")
    op.drop_index("ix_workspaces_provider_id", table_name="workspaces")
    op.drop_index("ix_workspaces_organization_id", table_name="workspaces")
    op.drop_index("ix_workspaces_id", table_name="workspaces")
    op.drop_table("workspaces")

    bind = op.get_bind()
    postgresql.ENUM(name=WS_ROLE).drop(bind, checkfirst=True)
    postgresql.ENUM(name=ORG_ROLE).drop(bind, checkfirst=True)
