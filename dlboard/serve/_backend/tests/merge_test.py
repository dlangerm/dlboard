"""Merging one project or experiment into another: everything moves to the target, and the emptied source is gone."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
import sqlalchemy as sa

from dlboard import models
from dlboard.conftest import EVERY_STORE_BACKEND, StoreBackend
from dlboard.models import ProjectRole
from dlboard.serve._backend import _sql_store_base as store_base
from dlboard.serve._backend._authorization import AuthorizingDataStore
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


@pytest.fixture(params=EVERY_STORE_BACKEND)
def store_backend(request: pytest.FixtureRequest) -> StoreBackend:
    return request.param


def _project(store: SQLLiteStore, name: str = "p") -> models.Project:
    return store.create_project(models.NewProject(name=name, description=""))


def _experiment(store: SQLLiteStore, project_id: models.ProjectId, name: str = "exp") -> models.Experiment:
    return store.create_experiment(models.NewExperiment(project_id=project_id, name=name))


def _ended_run(store: SQLLiteStore, experiment_id: models.ExperimentId) -> models.RunId:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.finish_run(run.id, models.RunStatus.FINISHED, pendulum.now("UTC"))
    return run.id


def _log_everything(
    store: SQLLiteStore, experiment_id: models.ExperimentId, run_id: models.RunId, user: models.User
) -> None:
    """A metric, hyperparameters, an artifact, a tag, a pin, a note and a view: one of each thing a merge moves."""
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={"loss": 1.0},
                step=0,
                experiment_id=experiment_id,
                run_id=run_id,
                timestamp_utc=pendulum.now("UTC"),
            )
        ]
    )
    store.log_hyperparams(models.NewHyperParams(run_id=run_id, experiment_id=experiment_id, raw_hparams="{}"))
    store.log_artifact_refs(
        [
            models.Artifact(
                key="img", fname="i.png", run_id=run_id, experiment_id=experiment_id, step=0, ref="ref://a"
            )
        ]
    )
    store.tag_runs(frozenset({run_id}), frozenset({"baseline"}), user)
    store.pin_runs(user.id, frozenset({run_id}))
    store.add_comment(models.NewComment(experiment_id=experiment_id, author_id=user.id, body="note"))
    store.create_view(
        BasicExperimentPage,
        models.NewPage[Any, Any](experiment_id=experiment_id, owner_id=user.id, name="mine"),
    )


def _referencing_rows(
    store: SQLLiteStore, model: type[models.Project | models.Experiment], entity_id: int
) -> int:
    """How many rows of any table still name `entity_id` of `model`."""
    total = 0
    for child, column in store_base._referencing(model):
        table = store.tables[child]
        ((count,),) = store._execute(sa.select(sa.func.count()).where(table.c[column] == entity_id))
        total += count
    return total


def test_merging_an_experiment_moves_everything_logged_to_it_into_the_target(
    store: SQLLiteStore, admin: models.User
) -> None:
    project = _project(store)
    source, target = _experiment(store, project.id, "a"), _experiment(store, project.id, "b")
    run_id = _ended_run(store, source.id)
    _log_everything(store, source.id, run_id, admin)

    store.merge_experiments(source.id, target.id, admin)

    assert store.get_experiment(source.id) is None
    assert _referencing_rows(store, models.Experiment, source.id) == 0
    assert [run.id for run in store.get_runs(target.id, run_ids=None)] == [run_id]
    assert len(store.metric_series(target.id, run_id=run_id, key="loss", after=None, limit=10)) == 1
    assert [a.run_id for a in store.fetch_artifacts(experiment_id=target.id, run_ids=None)] == [run_id]
    assert store.run_tags(frozenset({run_id})) == {run_id: ["baseline"]}
    assert [c.body for c in store.list_comments(target.id)] == ["note"]
    assert [v.name for v in store.list_views(target.id, admin.id)] == ["mine"]
    (entry,) = [e for e in store.list_audit_log(admin) if e.action is models.AuditAction.MERGE]
    assert (entry.entity_type, entry.entity_id) == (models.EntityType.EXPERIMENT, source.id)
    assert json.loads(entry.details)["into"] == target.id


def test_the_targets_layout_and_settings_stand_and_the_sources_are_dropped(
    store: SQLLiteStore, admin: models.User
) -> None:
    project = _project(store)
    source, target = _experiment(store, project.id, "a"), _experiment(store, project.id, "b")
    target_layout = store.get_or_create_page(BasicExperimentPage, experiment_id=target.id)
    store.get_or_create_page(BasicExperimentPage, experiment_id=source.id)
    for experiment in (source, target):
        store.put_scoped_setting("plugin.rule", project.id, experiment.id, {"of": experiment.id}, admin)

    store.merge_experiments(source.id, target.id, admin)

    assert store.get_or_create_page(BasicExperimentPage, experiment_id=target.id).id == target_layout.id
    setting = store.get_scoped_settings("plugin.rule", project.id).experiments[target.id]
    assert setting.value == {"of": target.id}


def test_an_experiment_with_a_run_still_running_is_not_merged(
    store: SQLLiteStore, admin: models.User
) -> None:
    project = _project(store)
    source, target = _experiment(store, project.id, "a"), _experiment(store, project.id, "b")
    running = store.create_run(models.NewRun(experiment_id=source.id))

    with pytest.raises(models.MergeRefusedError, match="still running"):
        store.merge_experiments(source.id, target.id, admin)

    assert store.get_run(running.id) == running
    assert store.get_experiment(source.id) is not None


@pytest.mark.parametrize("same_project", [True, False], ids=["into-itself", "across-projects"])
def test_an_experiment_is_only_merged_into_another_of_its_project(
    store: SQLLiteStore, admin: models.User, *, same_project: bool
) -> None:
    source = _experiment(store, _project(store).id)
    target = source if same_project else _experiment(store, _project(store, "other").id)

    with pytest.raises(models.MergeRefusedError):
        store.merge_experiments(source.id, target.id, admin)


def test_merging_a_project_moves_its_experiments_and_merges_those_named_as_the_targets(
    store: SQLLiteStore, admin: models.User
) -> None:
    source, target = _project(store, "mnist"), _project(store, "mnist")
    clashing, own = _experiment(store, source.id, "exp"), _experiment(store, source.id, "only-in-source")
    trashed = _experiment(store, source.id, "trashed")
    store.delete_experiment(trashed.id, admin)
    targets = _experiment(store, target.id, "exp")
    moved_run, merged_run = _ended_run(store, own.id), _ended_run(store, clashing.id)
    _log_everything(store, clashing.id, merged_run, admin)

    store.merge_projects(source.id, target.id, admin)

    assert store.get_project(source.id) is None
    assert _referencing_rows(store, models.Project, source.id) == 0
    assert _referencing_rows(store, models.Experiment, clashing.id) == 0
    assert {e.name: e.id for e in store.get_experiments(target.id)} == {
        "exp": targets.id,
        "only-in-source": own.id,
    }
    assert trashed.id in {e.id for e in store.list_deleted_experiments()}
    assert [run.id for run in store.get_runs(own.id, run_ids=None)] == [moved_run]
    assert [run.id for run in store.get_runs(targets.id, run_ids=None)] == [merged_run]
    store.restore_experiment(trashed.id, admin)
    assert store.get_experiment(trashed.id) == trashed.model_copy(update={"project_id": target.id})


def test_a_project_merge_refused_for_a_running_run_changes_nothing(
    store: SQLLiteStore, admin: models.User
) -> None:
    source, target = _project(store), _project(store)
    clashing, own = _experiment(store, source.id, "exp"), _experiment(store, source.id, "own")
    _experiment(store, target.id, "exp")
    store.create_run(models.NewRun(experiment_id=clashing.id))

    with pytest.raises(models.MergeRefusedError, match="still running"):
        store.merge_projects(source.id, target.id, admin)

    assert store.get_experiment(own.id) == own


def test_a_running_run_of_an_experiment_that_only_moves_does_not_refuse_the_merge(
    store: SQLLiteStore, admin: models.User
) -> None:
    source, target = _project(store), _project(store)
    own = _experiment(store, source.id, "own")
    running = store.create_run(models.NewRun(experiment_id=own.id))

    store.merge_projects(source.id, target.id, admin)

    assert store.run_places(frozenset({running.id}))[running.id].project.id == target.id


def test_merging_a_project_keeps_each_members_greater_role(store: SQLLiteStore, admin: models.User) -> None:
    alice, bob, carol = (
        store.get_or_create_user(models.Principal.unverified(n)) for n in ("alice", "bob", "carol")
    )
    source = store.create_project(
        models.NewProject(name="p", description="", everyone_role=ProjectRole.VIEWER), owner_id=alice.id
    )
    target = store.create_project(models.NewProject(name="p", description=""), owner_id=bob.id)
    store.set_project_grant(
        models.NewProjectGrant(project_id=source.id, user_id=bob.id, role=ProjectRole.VIEWER)
    )
    store.set_project_grant(
        models.NewProjectGrant(project_id=source.id, user_id=carol.id, role=ProjectRole.EDITOR)
    )
    store.set_project_grant(
        models.NewProjectGrant(project_id=target.id, user_id=carol.id, role=ProjectRole.VIEWER)
    )

    store.merge_projects(source.id, target.id, admin)

    roles = {grant.user_id: grant.role for grant in store.list_project_grants([target.id])}
    assert roles == {alice.id: ProjectRole.OWNER, bob.id: ProjectRole.OWNER, carol.id: ProjectRole.EDITOR}
    merged = store.get_project(target.id)
    assert merged is not None
    assert merged.everyone_role is ProjectRole.VIEWER


def test_merging_a_project_folds_its_tags_into_the_targets_of_one_name(
    store: SQLLiteStore, admin: models.User
) -> None:
    source, target = _project(store), _project(store)
    source_run = _ended_run(store, _experiment(store, source.id).id)
    target_run = _ended_run(store, _experiment(store, target.id, "other").id)
    store.tag_runs(frozenset({source_run}), frozenset({"baseline", "only-source"}), admin)
    store.tag_runs(frozenset({target_run}), frozenset({"baseline"}), admin)

    store.merge_projects(source.id, target.id, admin)

    assert store.search_tags(target.id, limit=10) == ["baseline", "only-source"]
    assert store.run_tags(frozenset({source_run, target_run})) == {
        source_run: ["baseline", "only-source"],
        target_run: ["baseline"],
    }


@pytest.mark.parametrize(
    ("source_role", "target_role", "allowed"),
    [
        (ProjectRole.OWNER, ProjectRole.OWNER, True),
        (ProjectRole.OWNER, ProjectRole.EDITOR, False),
        (ProjectRole.EDITOR, ProjectRole.OWNER, False),
    ],
)
def test_only_an_owner_of_both_projects_merges_them(
    store: SQLLiteStore,
    admin: models.User,
    source_role: ProjectRole,
    target_role: ProjectRole,
    *,
    allowed: bool,
) -> None:
    del admin  # the first user is the admin: bob must not be
    bob = store.get_or_create_user(models.Principal.unverified("bob"))
    source, target = _project(store), _project(store)
    for project, role in ((source, source_role), (target, target_role)):
        store.set_project_grant(models.NewProjectGrant(project_id=project.id, user_id=bob.id, role=role))
    as_bob = AuthorizingDataStore(store, bob, enforce_grants=True)

    if allowed:
        as_bob.merge_projects(source.id, target.id, bob)
    else:
        with pytest.raises(PermissionError):
            as_bob.merge_projects(source.id, target.id, bob)
    assert (store.get_project(source.id) is None) is allowed


@pytest.mark.parametrize(("role", "allowed"), [(ProjectRole.EDITOR, True), (ProjectRole.VIEWER, False)])
def test_an_editor_merges_experiments_of_their_project(
    store: SQLLiteStore, admin: models.User, role: ProjectRole, *, allowed: bool
) -> None:
    del admin
    bob = store.get_or_create_user(models.Principal.unverified("bob"))
    project = _project(store)
    source, target = _experiment(store, project.id, "a"), _experiment(store, project.id, "b")
    store.set_project_grant(models.NewProjectGrant(project_id=project.id, user_id=bob.id, role=role))
    as_bob = AuthorizingDataStore(store, bob, enforce_grants=True)

    if allowed:
        as_bob.merge_experiments(source.id, target.id, bob)
    else:
        with pytest.raises(PermissionError):
            as_bob.merge_experiments(source.id, target.id, bob)
    assert (store.get_experiment(source.id) is None) is allowed
