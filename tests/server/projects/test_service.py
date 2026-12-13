# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest

from openviking.server.projects.file_store import FileProjectStore
from openviking.server.projects.models import ModuleCreateRequest, ProjectCreateRequest
from openviking.server.projects.service import Actor, ProjectService
from openviking.server.projects.store import ProjectNotFoundError
from openviking_cli.exceptions import FailedPreconditionError


class FakeAccounts:
    def __init__(self):
        self.groups = {}
        self.users = {"u1": object(), "u2": object()}

    async def create_group(self, account_id, group_id):
        self.groups.setdefault(group_id, set())

    async def get_groups(self, account_id):
        return [type("Group", (), {"group_id": group}) for group in self.groups]

    async def get_group_members(self, account_id, group_id):
        return sorted(self.groups.get(group_id, set()))

    async def get_user_group_ids(self, account_id, user_id):
        return tuple(group for group, members in self.groups.items() if user_id in members)

    async def add_group_members(self, account_id, group_id, user_ids):
        self.groups.setdefault(group_id, set()).update(user_ids)
        return True

    async def remove_group_members(self, account_id, group_id, user_ids):
        for user_id in user_ids:
            self.groups.get(group_id, set()).discard(user_id)
        return True

    async def get_user(self, account_id, user_id):
        return self.users.get(user_id)


class FakeACL:
    def __init__(self, exists=True):
        self.exists = exists
        self.grants = []
        self.created = []

    async def grant(self, uri, principal, level):
        self.grants.append((uri, principal, level))

    async def can_read(self, uri, actor):
        return actor.is_admin or "tech" not in uri or "sales" not in actor.group_ids

    async def can_write(self, uri, actor):
        if actor.is_admin:
            return True
        if "/team" in uri:
            return bool({"p1-dev", "p1-pm"} & set(actor.group_ids))
        if "/tech" in uri:
            return bool({"p1-dev", "p1-eng"} & set(actor.group_ids))
        return "p1-pm" in actor.group_ids

    async def resource_exists(self, uri):
        return self.exists

    async def create_area(self, uri):
        self.created.append(uri)


def admin():
    return Actor("acct", "admin", "admin")


def user(*groups):
    return Actor("acct", "u1", "user", tuple(groups))


@pytest.fixture
def store(tmp_path):
    return FileProjectStore(root=tmp_path / "control")


@pytest.fixture
def accounts():
    return FakeAccounts()


@pytest.fixture
def acl():
    return FakeACL()


@pytest.mark.asyncio
async def test_adopt_never_modifies_existing_acl(store, accounts, acl):
    for role in ("dev", "pm", "eng", "sales"):
        await accounts.create_group("acct", f"p1-{role}")
    service = ProjectService(store, accounts, acl)
    request = ProjectCreateRequest(id="p1", name="P1", provision_mode="adopt")
    project = await service.create_or_adopt(admin(), request)
    assert project.provision_mode == "adopt"
    assert acl.grants == []
    assert acl.created == []
    assert project.default_module_id


@pytest.mark.asyncio
async def test_adopt_missing_group_reports_prerequisites(store, accounts, acl):
    service = ProjectService(store, accounts, acl)
    with pytest.raises(FailedPreconditionError) as caught:
        await service.create_or_adopt(
            admin(), ProjectCreateRequest(id="p1", name="P1", provision_mode="adopt")
        )
    assert "missing" in caught.value.details


@pytest.mark.asyncio
async def test_member_roles_use_account_store_and_other_project_untouched(store, accounts, acl):
    service = ProjectService(store, accounts, acl)
    await service.create_or_adopt(admin(), ProjectCreateRequest(id="p1", name="P1"))
    await service.create_or_adopt(admin(), ProjectCreateRequest(id="p2", name="P2"))
    await service.set_member_roles(admin(), "p1", "u1", ["dev", "pm"])
    await service.set_member_roles(admin(), "p2", "u1", ["sales"])

    await service.set_member_roles(admin(), "p1", "u1", ["sales"])
    groups = await accounts.get_user_group_ids("acct", "u1")
    assert "p1-dev" not in groups and "p1-pm" not in groups and "p1-sales" in groups
    assert "p2-sales" in groups

    members = await service.list_members(user("p1-sales"), "p1")
    assert members == [{"user_id": "u1", "roles": ["sales"]}]


@pytest.mark.asyncio
async def test_non_member_get_is_hidden(store, accounts, acl):
    service = ProjectService(store, accounts, acl)
    await service.create_or_adopt(admin(), ProjectCreateRequest(id="p1", name="P1"))
    with pytest.raises(ProjectNotFoundError):
        await service.access(user("p2-dev"), "p1")


@pytest.mark.asyncio
async def test_sales_module_tree_is_minimal_and_resolution_falls_back(store, accounts, acl):
    service = ProjectService(store, accounts, acl)
    project = await service.create_or_adopt(admin(), ProjectCreateRequest(id="p1", name="P1"))
    api = await service.create_module(
        admin(), "p1", ModuleCreateRequest(name="api", path="src/api")
    )
    sales = user("p1-sales")
    visible = await service.modules(sales, "p1")
    assert [module.module_id for module in visible] == [project.default_module_id]
    resolved = await service.resolve_module(sales, "p1", "web/index.ts")
    assert resolved.module_id == project.default_module_id
    resolved = await service.resolve_module(user("p1-dev"), "p1", "src/api/v1")
    assert resolved.module_id == api.module_id


@pytest.mark.asyncio
async def test_effective_permissions_use_acl_not_only_group_names(store, accounts, acl):
    service = ProjectService(store, accounts, acl)
    project = await service.create_or_adopt(admin(), ProjectCreateRequest(id="p1", name="P1"))
    permissions = await service.effective_permissions(user("p1-pm"), project)
    assert permissions["can_read_technical"] is True
    assert permissions["writable_areas"] == ["team", "public"]
    sales_permissions = await service.effective_permissions(user("p1-sales"), project)
    assert sales_permissions["can_read_technical"] is False
    assert sales_permissions["writable_areas"] == []
