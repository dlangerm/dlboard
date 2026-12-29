from __future__ import annotations

from typing import TYPE_CHECKING, Any

from dlboard import models
from dlboard.models import NewPage, PanelInstance
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage

if TYPE_CHECKING:
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


def _view(
    store: SQLLiteStore, experiment_id: models.ExperimentId, owner: models.User, name: str
) -> models.ViewId:
    view = store.create_view(
        BasicExperimentPage,
        NewPage[Any, Any](
            experiment_id=experiment_id,
            owner_id=owner.id,
            name=name,
            panels=[PanelInstance[Any, Any](name=name)],
        ),
    )
    return view.id


def test_views_never_stand_in_for_the_shared_page(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    owner = store.get_or_create_user(models.Principal.unverified("me"))
    view_id = _view(store, experiment_id, owner, "mine")

    shared = store.get_or_create_page(BasicExperimentPage, experiment_id=experiment_id)

    assert shared.id != view_id
    assert shared.owner_id is None
    assert shared.panels == []
    assert store.get_view(BasicExperimentPage, shared.id) is None


def test_each_user_lists_and_deletes_only_their_own_views(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    me, them = (
        store.get_or_create_user(models.Principal.unverified("me")),
        store.get_or_create_user(models.Principal.unverified("them")),
    )
    b = _view(store, experiment_id, me, "b")
    a = _view(store, experiment_id, me, "a")
    theirs = _view(store, experiment_id, them, "theirs")

    assert store.list_views(experiment_id, me.id) == [
        models.ViewSummary(id=a, name="a"),
        models.ViewSummary(id=b, name="b"),
    ]
    store.delete_view(theirs, me.id)
    store.delete_view(a, me.id)

    assert store.get_view(BasicExperimentPage, theirs) is not None
    assert store.get_view(BasicExperimentPage, a) is None
    assert [v.id for v in store.list_views(experiment_id, me.id)] == [b]


def test_a_saved_panel_keeps_its_layout_where_a_panel_made_now_fills(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A panel saved before "fill" was the default (#970) named the "packed" it had, so it keeps it."""
    owner = store.get_or_create_user(models.Principal.unverified("me"))
    view = store.create_view(
        BasicExperimentPage,
        NewPage[Any, Any](
            experiment_id=experiment_id,
            owner_id=owner.id,
            name="layouts",
            panels=[
                PanelInstance[Any, Any](name="saved", layout="packed"),
                PanelInstance[Any, Any](name="new"),
            ],
        ),
    )

    saved = store.get_view(BasicExperimentPage, view.id)

    assert saved is not None
    assert [panel.layout for panel in saved.panels] == ["packed", "fill"]
