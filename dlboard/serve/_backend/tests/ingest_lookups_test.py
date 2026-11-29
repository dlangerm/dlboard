"""
What a logged batch reads before it is written: who sent it, and whether they may (#860).

Every batch of every run pays it, so it is a fixed few statements, and none of them grows with what else the server
holds: a server taking batches from thousands of runs at once pays it thousands of times every few seconds.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

import pytest

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend, create_entity_chain, recorded_statements
from dlboard.models import ProjectRole, Scope
from dlboard.serve._backend import _api_tokens
from dlboard.serve._backend._authorization import AuthorizingDataStore

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


class _Sender(StrEnum):
    """Who sends the batch, and so how their role on its project is found."""

    ADMIN = "an admin"
    MEMBER = "a member of the project"
    ANYONE = "anyone, the project being open to everyone"


_READS = {_Sender.ADMIN: 2, _Sender.MEMBER: 3, _Sender.ANYONE: 3}
"""The token with its user, then where the run lives; and, but for an admin, the sender's grants."""


@pytest.mark.parametrize("neighbours", [0, 20])
@pytest.mark.parametrize("sender", list(_Sender))
def test_a_batch_reads_a_fixed_few_statements_whatever_else_the_server_holds(
    store: SQLLiteStore, sender: _Sender, neighbours: int
) -> None:
    chain = create_entity_chain(store)
    for n in range(neighbours):
        store.create_project(models.NewProject(name=f"neighbour {n}", description=""))
    # The store's first user is its bootstrap admin: someone else signs in first.
    store.get_or_create_user(models.Principal.unverified("first"))
    user = store.get_or_create_user(models.Principal.unverified("sender"))
    match sender:
        case _Sender.ADMIN:
            user = store.update_user(user.model_copy(update={"scopes": [Scope.ALL]}))
        case _Sender.MEMBER:
            store.set_project_grant(
                models.NewProjectGrant(project_id=chain.project_id, user_id=user.id, role=ProjectRole.EDITOR)
            )
        case _Sender.ANYONE:
            project = store.get_project(chain.project_id)
            assert project is not None
            store.update_project(project.model_copy(update={"everyone_role": ProjectRole.EDITOR}))
    _, raw = _api_tokens.mint_api_token(store, user, "ci")

    with recorded_statements(store._engine) as statements:
        bearer = _api_tokens.user_for_token(store, raw)
        assert bearer is not None
        # What `log_metrics`, `log_artifact_refs` and an upload ask before they write.
        AuthorizingDataStore(store, bearer.user, enforce_grants=True).require_runs_write(
            {(chain.run_id, chain.experiment_id)}
        )

    reads = [s for s in statements if s.sql.lstrip().startswith("SELECT")]
    assert len(reads) == _READS[sender], [s.sql for s in reads]
    # Each one a row at most, however many projects there are: never every project to find the sender's role on one.
    with store._engine.connect() as conn:
        rows = [len(conn.exec_driver_sql(s.sql, s.parameters).all()) for s in reads]
    assert max(rows) <= 1, rows
