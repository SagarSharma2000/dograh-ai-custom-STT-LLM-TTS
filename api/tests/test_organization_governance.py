"""Unit tests for the organisation and workspace governance rules.

These are pure functions on purpose: no database, no FastAPI app, no fixtures.
Every rule that decides who may do what, and how many of a thing may exist, is
tested here rather than through the route layer.
"""

import pytest

from api.services.organization_governance import (
    MAX_ACTIVE_API_KEYS_PER_ORGANIZATION,
    MAX_ORGANIZATIONS_OWNED,
    MAX_WORKSPACES_PER_INVITE,
    MAX_WORKSPACES_PER_ORGANIZATION,
    ApiKeyLimitError,
    DefaultWorkspaceError,
    GovernanceError,
    InvitationGrantError,
    LastOwnerError,
    Membership,
    OrganizationLimitError,
    WorkspaceLimitError,
    WorkspaceSelectionError,
    assert_api_key_capacity,
    assert_can_change_organization_role,
    assert_can_leave,
    assert_can_remove_member,
    assert_organization_capacity,
    assert_single_default,
    assert_workspace_capacity,
    assert_workspace_in_organization,
    default_workspace_provider_id,
    effective_workspace_role,
    has_organization_role,
    has_workspace_role,
    next_workspace_after_removal,
    validate_invitation_grants,
)


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("org_role", "workspace_role", "expected"),
    [
        ("owner", None, "admin"),
        ("owner", "viewer", "admin"),
        ("owner", "editor", "admin"),
        ("member", "editor", "editor"),
        ("member", "viewer", "viewer"),
        ("member", None, None),
        (None, "admin", "admin"),
        (None, None, None),
    ],
)
def test_effective_workspace_role(org_role, workspace_role, expected):
    assert effective_workspace_role(org_role, workspace_role) == expected


@pytest.mark.parametrize(
    ("org_role", "workspace_role", "minimum", "allowed"),
    [
        ("owner", None, "admin", True),
        ("member", "admin", "admin", True),
        ("member", "editor", "admin", False),
        ("member", "editor", "editor", True),
        ("member", "editor", "viewer", True),
        ("member", "viewer", "editor", False),
        ("member", None, "viewer", False),
    ],
)
def test_has_workspace_role(org_role, workspace_role, minimum, allowed):
    assert has_workspace_role(org_role, workspace_role, minimum) is allowed


@pytest.mark.parametrize(
    ("role", "minimum", "allowed"),
    [
        ("owner", "owner", True),
        ("owner", "member", True),
        ("member", "member", True),
        ("member", "owner", False),
        (None, "member", False),
        ("admin", "member", False),  # an org-level admin role does not exist
    ],
)
def test_has_organization_role(role, minimum, allowed):
    assert has_organization_role(role, minimum) is allowed


# ---------------------------------------------------------------------------
# The last-owner rule
# ---------------------------------------------------------------------------


def test_last_owner_cannot_be_demoted():
    with pytest.raises(LastOwnerError):
        assert_can_change_organization_role(
            current_role="owner", new_role="member", owner_count=1
        )


def test_owner_can_be_demoted_when_another_owner_exists():
    assert_can_change_organization_role(
        current_role="owner", new_role="member", owner_count=2
    )


def test_resending_the_same_role_is_allowed_for_the_last_owner():
    assert_can_change_organization_role(
        current_role="owner", new_role="owner", owner_count=1
    )


def test_promoting_a_member_is_always_allowed():
    assert_can_change_organization_role(
        current_role="member", new_role="owner", owner_count=1
    )


def test_unknown_role_is_rejected():
    with pytest.raises(GovernanceError) as excinfo:
        assert_can_change_organization_role(
            current_role="admin", new_role="member", owner_count=5
        )
    assert excinfo.value.code == "governance_error"


def test_last_owner_cannot_be_removed():
    with pytest.raises(LastOwnerError):
        assert_can_remove_member(role="owner", owner_count=1)


def test_member_can_be_removed():
    assert_can_remove_member(role="member", owner_count=1)


def test_last_owner_cannot_leave():
    with pytest.raises(LastOwnerError):
        assert_can_leave(role="owner", owner_count=1)


def test_member_can_leave():
    assert_can_leave(role="member", owner_count=3)


def test_error_codes_are_stable():
    error = LastOwnerError("boom")
    assert error.as_dict() == {"code": "last_owner", "message": "boom"}


# ---------------------------------------------------------------------------
# Caps
# ---------------------------------------------------------------------------


def test_workspace_cap_allows_one_below_the_limit():
    assert_workspace_capacity(MAX_WORKSPACES_PER_ORGANIZATION - 1)


def test_workspace_cap_rejects_at_the_limit():
    with pytest.raises(WorkspaceLimitError):
        assert_workspace_capacity(MAX_WORKSPACES_PER_ORGANIZATION)


def test_organization_cap():
    assert_organization_capacity(MAX_ORGANIZATIONS_OWNED - 1)
    with pytest.raises(OrganizationLimitError):
        assert_organization_capacity(MAX_ORGANIZATIONS_OWNED)


def test_api_key_cap():
    assert_api_key_capacity(MAX_ACTIVE_API_KEYS_PER_ORGANIZATION - 1)
    with pytest.raises(ApiKeyLimitError):
        assert_api_key_capacity(MAX_ACTIVE_API_KEYS_PER_ORGANIZATION)


# ---------------------------------------------------------------------------
# Invitation grants
# ---------------------------------------------------------------------------


def test_grants_are_deduplicated_and_keep_their_order():
    assert validate_invitation_grants([3, 1, 3, 2]) == [3, 1, 2]


def test_grants_at_the_cap_are_allowed():
    ids = list(range(MAX_WORKSPACES_PER_INVITE))
    assert validate_invitation_grants(ids) == ids


def test_grants_over_the_cap_are_rejected():
    with pytest.raises(InvitationGrantError):
        validate_invitation_grants(range(MAX_WORKSPACES_PER_INVITE + 1))


def test_an_invitation_must_grant_at_least_one_workspace():
    with pytest.raises(InvitationGrantError):
        validate_invitation_grants([])


# ---------------------------------------------------------------------------
# Default workspace and selection
# ---------------------------------------------------------------------------


def test_exactly_one_default_workspace_is_required():
    assert_single_default(default_workspace_ids=[7])
    with pytest.raises(DefaultWorkspaceError):
        assert_single_default(default_workspace_ids=[])
    with pytest.raises(DefaultWorkspaceError):
        assert_single_default(default_workspace_ids=[7, 8])


def test_workspace_must_belong_to_the_selected_organization():
    assert_workspace_in_organization(workspace_organization_id=1, organization_id=1)
    with pytest.raises(WorkspaceSelectionError):
        assert_workspace_in_organization(workspace_organization_id=2, organization_id=1)


def test_removal_prefers_the_default_workspace():
    memberships = [Membership(1, "editor"), Membership(2, "viewer")]
    assert (
        next_workspace_after_removal(
            memberships, removed_workspace_id=1, default_workspace_id=2
        )
        == 2
    )


def test_removal_falls_back_to_the_first_remaining_membership():
    memberships = [Membership(1, "editor"), Membership(2, "viewer")]
    assert (
        next_workspace_after_removal(
            memberships, removed_workspace_id=1, default_workspace_id=None
        )
        == 2
    )


def test_removal_of_the_last_workspace_returns_none():
    assert (
        next_workspace_after_removal(
            [Membership(1, "editor")], removed_workspace_id=1, default_workspace_id=1
        )
        is None
    )


def test_default_workspace_provider_id_is_deterministic_and_prefixed():
    first = default_workspace_provider_id(42)
    assert first == default_workspace_provider_id(42)
    assert first.startswith("ws_")
    assert len(first) == len("ws_") + 32
    assert first != default_workspace_provider_id(43)
