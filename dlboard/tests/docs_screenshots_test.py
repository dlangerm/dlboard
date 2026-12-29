"""
Renders the screenshots embedded in the docs from the same browser harness `browser_test.py` uses.

The PNGs in `docs/images/` are committed, and `test_doc_screenshot` re-renders each one and fails if
it no longer matches -- so a UI change that isn't reflected in the docs (or a bug that changes how
the app looks) fails CI instead of going stale. The app serves its own font, so a render on any
machine matches CI's: on a mismatch, re-run with `--screenshots=update` and commit. CI also uploads
`screenshot-diffs/` (the fresh render plus a diff image) as a workflow artifact.

Run with `--screenshots=check` (compare) or `--screenshots=update` (overwrite `docs/images/`); see
`dlboard/conftest.py` for how those runs are isolated from every other test.
"""

from __future__ import annotations

import functools
import io
import math
import re
import tempfile
import time
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import numpy as np
import pendulum
import pytest
from matplotlib.figure import Figure as MplFigure
from PIL import Image as PILImage
from playwright.sync_api import expect

from dlboard import models
from dlboard.client._console import ConsoleChunk
from dlboard.client._context import Diff
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.client._sample_windows import window_metrics
from dlboard.client.artifacts.figure import Figure
from dlboard.client.artifacts.file import File
from dlboard.client.artifacts.overlay import Box, Overlay, Point, Polyline, Shape
from dlboard.client.artifacts.plotly import PlotlyFigure
from dlboard.client.histograms import ExponentialBinning
from dlboard.conftest import ScreenshotMode, builtin_chart_types
from dlboard.models import CONSOLE_KEY, RUN_CONTEXT_DIFF_KEY, FileKind
from dlboard.plugins.retention import _section as retention
from dlboard.serve import get_system_data_store
from dlboard.serve._constants import NAVBAR_RESIZE_HANDLE_ID, NAVBAR_RUN_LIST_ID
from dlboard.serve._pages._experiment._chart_autogen import ARTIFACT_PANEL_SUFFIX, AutoTab
from dlboard.serve._pages._experiment._ids import PAGE_EXPERIMENT_ID
from dlboard.serve._pages._experiment._notes import NOTES_THREAD_ID
from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
from dlboard.serve._pages._experiment._run_compare import MAX_COMPARED_RUNS
from dlboard.serve._pages._experiment._runs_table import NAVBAR_HPARAM_DATATABLE_ID
from dlboard.serve._pages._run_list import RunListSurface
from dlboard.serve._pages._run_list._ids import bar_id
from dlboard.serve._pages._simple_project_page import PROJECT_TABS_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from dash import Dash
    from playwright.sync_api import FloatRect, Locator, Page

    from dlboard.models import DataStore, Histogram

REPO_ROOT = Path(__file__).parents[2]
IMAGES_DIR = REPO_ROOT / "docs" / "images"
DIFFS_DIR = REPO_ROOT / "screenshot-diffs"

_VIEWPORT = {"width": 1440, "height": 900}
_CHANNEL_TOLERANCE = 16
"""
Per-channel difference (out of 255) below which two pixels count as identical (anti-aliasing noise).

An image drawn smaller than it is (a table chart's thumbnails, 400 pixels to 56) is resampled, and another machine's
resampling lands a few pixels of it a little off: 12, on the CI runner that failed this check (#506). A word that
changed is off by a hundred or more, so there is room above the noise before a real change slips under it.
"""
_MAX_DIFFERING_PIXEL_FRACTION = 0.00001
"""
Fraction of an image's pixels that may differ by more than `_CHANNEL_TOLERANCE`: about a dozen of a
1440x900 render. That's room for the stray anti-aliased pixel or two another machine's text
rasterizing leaves behind (a few pixels, measured), and nowhere near a changed word -- "4 runs" becoming
"5 runs" is around 60. It used to be 0.001, some 1,300 pixels, which let whole edited lines of text
through and left the docs images quietly out of date.
"""
_STABLE_ATTEMPTS = 20
_ARTIFACT_INGEST_TIMEOUT_S = 30

_T0 = pendulum.datetime(2026, 1, 1, 9, tz="UTC")
_N_STEPS = 60
_IMAGE_STEPS = (0, 20, 40, 59)
_PROJECT_NAME = "image-classification"
_EXPERIMENT_NAME = "lr-sweep"
_CONFUSION_KEY = "samples/confusion_matrix"
_GRAD_KEY = "grad_norm/layer1"
_PR_CURVE_KEY = "eval/pr_curve"
_NOW = _T0.add(days=1)
_CONFUSION_OVERLAYS: dict[str, list[Shape]] = {
    "confused": [
        Box(x=0.52, y=0.32, width=0.1, height=0.1, label="3 vs 5", color="#ff3b30"),
        Box(x=0.82, y=0.62, width=0.1, height=0.1, label="8 vs 9", color="#ff9500"),
    ],
    "correct": [Polyline(points=[Point(0.2, 0.14), Point(0.92, 0.8)], label="diagonal", color="#34c759")],
}
"""Overlays of the confusion matrix, by name: the cells it mixes up, and the diagonal it should be."""


_UNCOMMITTED = """\
diff --git a/configs/sweep.yaml b/configs/sweep.yaml
index 3f2a9c1..8d41e07 100644
--- a/configs/sweep.yaml
+++ b/configs/sweep.yaml
@@ -4,6 +4,7 @@ optimizer: adamw
 lr: [1e-4, 3e-4, 1e-3, 3e-3]
 batch_size: [32, 64]
-warmup_steps: 0
+warmup_steps: 500
+clip_grad_norm: 1.0
 epochs: 60
diff --git a/train.py b/train.py
index 51c0e2a..b7d93f4 100644
--- a/train.py
+++ b/train.py
@@ -88,9 +88,11 @@ def train_step(model, batch, optimizer, scheduler):
     loss = criterion(model(batch.inputs), batch.targets)
     optimizer.zero_grad()
     loss.backward()
+    if config.clip_grad_norm:
+        torch.nn.utils.clip_grad_norm_(model.parameters(), config.clip_grad_norm)
     optimizer.step()
-    scheduler.step()
+    scheduler.step(loss.item())
     return loss.item()
"""
"""The changes the last run of the sweep was started with, not yet committed: what its diff chart shows."""


def _frozen_now(tz: str | None = None) -> pendulum.DateTime:
    """Stands in for `pendulum.now` while the demo runs: always `_NOW`, in whichever zone is asked for."""
    return _NOW.in_timezone(tz) if tz else _NOW


class DocScreenshot(StrEnum):
    """Every screenshot the docs embed; the value is the PNG's name in `docs/images/`."""

    HOME = "home"
    HOME_LIGHT = "home-light"
    PROJECT = "project"
    JUMP_PALETTE = "jump-palette"
    EXPERIMENT_CHARTS = "experiment-charts"
    IMAGE_SERIES = "image-series"
    IMAGE_VIEWER = "image-viewer"
    CHART_EDITOR = "chart-editor"
    PERSONAL_VIEWS = "personal-views"
    NOTES = "notes"
    RUN_COMPARE = "run-compare"
    TABLE_CHART = "table-chart"
    HISTOGRAM_CHART = "histogram-chart"
    COMPARISON = "comparison"
    RETENTION = "retention"
    PLOTLY_CHART = "plotly-chart"
    BAR_CHART = "bar-chart"
    LINE_CHART_METRICS = "line-chart-metrics"
    RUN_CONTEXT_CHART = "run-context-chart"
    # Last, and in this order: each seeds what it shows as it is staged (console output, system metrics, tags, files, a
    # family of metrics), which the shots before it must not show.
    HPARAM_CHARTS = "hparam-charts"
    GROUPED_LINE_CHART = "grouped-line-chart"
    CONSOLE_CHART = "console-chart"
    SYSTEM_METRICS = "system-metrics"
    RUN_TAGS = "run-tags"
    FILE_LIST = "file-list"
    SERIES_BAND = "series-band"
    GIT_DIFF_CHART = "git-diff-chart"

    @property
    def path(self) -> Path:
        """Where the committed PNG lives."""
        return IMAGES_DIR / f"{self.value}.png"


_CHARTS_SHOWN: dict[DocScreenshot, frozenset[str]] = {
    DocScreenshot.EXPERIMENT_CHARTS: frozenset({"line"}),
    DocScreenshot.IMAGE_SERIES: frozenset({"image"}),
    DocScreenshot.TABLE_CHART: frozenset({"table"}),
    DocScreenshot.HISTOGRAM_CHART: frozenset({"histogram"}),
    DocScreenshot.PLOTLY_CHART: frozenset({"plotly"}),
    DocScreenshot.BAR_CHART: frozenset({"bar"}),
    DocScreenshot.LINE_CHART_METRICS: frozenset({"line"}),
    DocScreenshot.RUN_CONTEXT_CHART: frozenset({"run_context"}),
    DocScreenshot.HPARAM_CHARTS: frozenset({"scatter", "parallel_coordinates"}),
    DocScreenshot.CONSOLE_CHART: frozenset({"console"}),
    DocScreenshot.FILE_LIST: frozenset({"files"}),
    DocScreenshot.SERIES_BAND: frozenset({"series_band"}),
    DocScreenshot.GIT_DIFF_CHART: frozenset({"git_diff"}),
}
"""The chart types each shot shows, which it is checked to draw (`data-chart-type`): every type has at least one."""

_DIALOG_SHOTS = frozenset({DocScreenshot.RUN_COMPARE, DocScreenshot.IMAGE_VIEWER})
"""The shots of a modal's dialog (`_stage` returns it), photographed within its whole pixels."""


class _Sweep(NamedTuple):
    name: str
    lr: float
    batch_size: int
    convergence_rate: float


_SWEEP = (
    _Sweep("lr=1e-2", 1e-2, 32, 0.09),
    _Sweep("lr=3e-3", 3e-3, 64, 0.07),
    _Sweep("lr=1e-3", 1e-3, 64, 0.04),
    _Sweep("lr=3e-4", 3e-4, 128, 0.02),
)


class Demo(NamedTuple):
    """IDs of the seeded data the scenes navigate to."""

    url: str
    project_id: models.ProjectId
    experiment_id: models.ExperimentId
    baseline_experiment_id: models.ExperimentId
    comparison_id: models.ViewId
    n_projects: int
    n_experiments: int


def _gradient_norms(step: int, convergence_rate: float, rng: np.random.Generator) -> Histogram:
    """A layer's per-sample gradient norms, binned like a real run's: they shrink and tighten as the loss converges."""
    progress = 1 - math.exp(-step * convergence_rate)
    norms = np.exp(rng.normal(-0.5 - 3.0 * progress, 0.9 - 0.4 * progress, 4000))
    return ExponentialBinning().histogram(cast("list[float]", norms.tolist()))


def _confusion_matrix(step: int, rng: np.random.Generator) -> MplFigure:
    """A 10-class confusion heatmap that sharpens along the diagonal as `step` grows."""
    progress = step / _N_STEPS
    counts = rng.random((10, 10)) * (1 - progress) * 20 + np.eye(10) * (20 + 80 * progress)
    # Small on purpose: the image-series chart shows it as a thumbnail, so the labels have to survive downscaling.
    fig = MplFigure(figsize=(4, 4), layout="constrained")
    ax = fig.subplots()
    ax.imshow(counts, cmap="Blues")
    ax.set(xticks=range(10), yticks=range(10), xlabel="Predicted", ylabel="Actual", title=f"Step {step}")
    return fig


def _pr_curve(step: int, convergence_rate: float) -> dict[str, Any]:
    """
    A precision-recall curve as a Plotly figure: it bows out toward the top-right corner as the run converges.

    Worked out, not sampled, so seeding it leaves the demo's random numbers (and every other screenshot) as they were.
    """
    recall = np.linspace(0, 1, 41)
    progress = 1 - math.exp(-step * convergence_rate)
    precision = 1 - 0.85 * recall ** (1 + 9 * progress)
    return {
        "data": [{"type": "scatter", "mode": "lines", "x": recall, "y": precision}],
        "layout": {
            "xaxis": {"title": {"text": "Recall"}, "range": [0, 1]},
            "yaxis": {"title": {"text": "Precision"}, "range": [0, 1.02]},
        },
    }


def _console_output(config: _Sweep) -> list[bytes]:
    """
    What a sweep run printed, as the two chunks a run logs it in: starting up, then training.

    Worked out from the run's settings, not sampled, like `_pr_curve`; a structlog JSON line or two among the plain ones,
    which the console draws with their level.
    """

    def loss(step: int) -> float:
        return 0.15 + 2.0 * math.exp(-step * config.convergence_rate)

    started = [
        "Using device cuda:0 (NVIDIA A100-SXM4-40GB)",
        "Files already downloaded and verified",
        f'{{"event": "dataloader ready", "level": "info", "batch_size": {config.batch_size}, "workers": 8}}',
    ]
    training = [
        *(
            f"step {step:>2}  loss/train={loss(step):.3f}  lr={config.lr:.0e}"
            for step in range(0, _N_STEPS, 10)
        ),
        '{"event": "val/acc has not improved for 10 steps", "level": "warning"}',
        f"step {_N_STEPS - 1}  loss/train={loss(_N_STEPS - 1):.3f}  lr={config.lr:.0e}",
        '{"event": "checkpoint saved", "level": "info", "path": "checkpoints/last.ckpt"}',
    ]
    return ["\n".join(lines).encode() + b"\n" for lines in (started, training)]


_CLASSES = 12
"""How many classes the sweep's per-class accuracy is logged for: a family, drawn as one band of its spread."""


def _per_class_accuracy(
    index: int, config: _Sweep, experiment_id: models.ExperimentId, run_id: models.RunId
) -> list[models.LoggedMetrics]:
    """
    A sweep run's validation accuracy of each class (`acc/class_0` ...), each class learned at a pace of its own.

    From a generator of the run's own, so they leave every other number in the demo as it was.
    """
    rng = np.random.default_rng(200 + index)
    pace: list[float] = rng.uniform(0.6, 1.4, _CLASSES).tolist()
    return [
        models.LoggedMetrics(
            experiment_id=experiment_id,
            run_id=run_id,
            step=step,
            metrics={
                f"acc/class_{label}": float(
                    0.95 - 0.7 * math.exp(-step * config.convergence_rate * pace[label]) + rng.normal(0, 0.01)
                )
                for label in range(_CLASSES)
            },
            timestamp_utc=_T0.add(hours=index, minutes=step),
        )
        for step in range(0, _N_STEPS, 3)
    ]


def _system_samples(
    index: int, experiment_id: models.ExperimentId, run_id: models.RunId
) -> list[models.LoggedMetrics]:
    """
    A sweep run's system metrics, a window every two minutes as it trained: its GPU's utilization and its process's memory.

    Keyed and stepped as a run's sampler logs them (`system/...`, at the training step of the sample), from a generator of the
    run's own, so they leave every other number in the demo as it was.
    """
    rng = np.random.default_rng(100 + index)

    def window(minute: int) -> dict[str, list[float]]:
        # Busy but for a wait on data now and then, and longer for an evaluation every so often.
        waits = rng.random(120) < (0.5 if minute % 40 == 20 else 0.12)
        busy = np.clip(rng.normal(0.88 + 0.03 * index, 0.03, 120), 0, 1)
        held = 2.1e9 + 0.4e9 * index + minute * 4e6 + rng.normal(0, 2e7, 120)
        held[:3] += 6e8 * (minute % 60 == 30)  # a spike of three seconds, while a checkpoint is written
        return {
            "system/hw.gpu.utilization/gpu0": np.where(waits, 0.3, busy).tolist(),
            "system/process.memory.usage": held.tolist(),
        }

    return [
        models.LoggedMetrics(
            experiment_id=experiment_id,
            run_id=run_id,
            step=minute,
            metrics=window_metrics(window(minute)),
            timestamp_utc=_T0.add(hours=index, minutes=minute),
        )
        for minute in range(0, _N_STEPS, 2)
    ]


def _seed_pins_and_comparison(store: DataStore[...], project_id: models.ProjectId) -> models.ViewId:
    """
    Pin a few of the demo's runs (the best learning rate red, the baseline blue, a candidate green by a teammate) and save a
    comparison of the sweep and the baseline that the project's team shares; its page's id.
    """
    me = store.get_or_create_user(models.Principal.unverified("demo")).id
    teammate = store.get_or_create_user(models.Principal.unverified("mira")).id
    runs = {
        run.name: run.id
        for experiment in store.get_experiments(project_id)
        for run in store.get_runs(experiment.id, limit=None, run_ids=None)
    }
    store.pin_runs(me, frozenset({runs["lr=1e-3"]}), models.PinColor.RED)
    store.pin_runs(me, frozenset({runs["baseline"]}), models.PinColor.BLUE)
    store.pin_runs(teammate, frozenset({runs["lr=3e-3"]}), models.PinColor.GREEN)
    panel = models.PanelInstance[Any, Any](
        name="Validation loss",
        charts=[models.ChartInstance(chart_type="line", parameters={"column": "loss/val", "x_axis": "step"})],
    )
    return store.create_comparison(
        models.Page[Any, Any],
        models.NewPage[Any, Any](
            project_id=project_id, owner_id=me, name="Sweep against the baseline", shared=True, panels=[panel]
        ),
        frozenset(runs.values()),
    ).id


@pytest.fixture(scope="session")
def demo(live_server_url: str, dlboard_app: Dash, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Demo]:
    """Seed the app, through the real REST client, with a small deterministic body of demo data."""
    # The app shows who's logged in (the OS login name, unless told otherwise), which would make
    # every machine's screenshots differ -- pin it for the whole run.
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("DLBOARD_USER", "demo")
    # Likewise the clock: cards read "active N minutes ago" off the server's own time. Frozen for
    # the whole run, every render sees the same "now" the demo data was written at.
    monkeypatch.setattr(pendulum, "now", _frozen_now)
    api = BasicDlboardAPI(live_server_url)
    rng = np.random.default_rng(0)
    artifact_dir = tmp_path_factory.mktemp("demo-artifacts")

    def project(name: str, description: str) -> models.Project:
        return api.create_project(models.NewProject(name=name, description=description, created_at=_T0))

    def experiment(project_id: models.ProjectId, name: str, description: str) -> models.Experiment:
        return api.create_experiment(
            models.NewExperiment(project_id=project_id, name=name, description=description, created_at=_T0)
        )

    main = project(_PROJECT_NAME, "ResNet-18 on CIFAR-10: learning-rate and augmentation studies.")
    project("speech-recognition", "Streaming conformer models on LibriSpeech.")
    project("text-summarization", "Fine-tuning small seq2seq models on long-form documents.")
    sweep = experiment(main.id, _EXPERIMENT_NAME, "Learning-rate sweep with AdamW, 60 steps per run.")
    experiment(main.id, "augmentation-ablation", "Which of RandAugment, MixUp and CutMix earns its keep.")
    baseline = experiment(
        main.id, "baseline", "The reference run every other experiment is compared against."
    )

    for index, config in enumerate(_SWEEP):
        run = api.create_run(
            models.NewRun(experiment_id=sweep.id, name=config.name, created_at=_T0.add(hours=index))
        )
        api.log_hyperparams(
            models.NewHyperParams.from_raw(
                run.id,
                sweep.id,
                {"lr": config.lr, "batch_size": config.batch_size, "optimizer": "adamw"},
            )
        )
        # What produced it, as `init` records it: one command line a learning rate, the last run started after a fix
        # landed, and the sweep spread over two machines. The run compare's Diff shows what two runs did not share.
        api.record_run_context(
            models.NewRunContext(
                run_id=run.id,
                experiment_id=sweep.id,
                git_commit="8d41e07b2c" if index == len(_SWEEP) - 1 else "3f2a9c1e5d",
                git_branch="lr-sweep",
                git_dirty=False,
                command=["python", "train.py", f"--lr={config.lr}", f"--batch-size={config.batch_size}"],
                hostname=f"gpu-node-{index % 2 + 1:02d}",
                python_version="3.12.7",
                packages={"torch": "2.5.1", "torchvision": "0.20.1"},
            )
        )
        steps = np.arange(_N_STEPS)
        train_loss = 0.15 + 2.0 * np.exp(-steps * config.convergence_rate) + rng.normal(0, 0.02, _N_STEPS)
        val_loss = 0.3 + 1.9 * np.exp(-steps * config.convergence_rate * 0.9) + rng.normal(0, 0.03, _N_STEPS)
        val_acc = 0.93 - 0.6 * np.exp(-steps * config.convergence_rate) + rng.normal(0, 0.01, _N_STEPS)
        # Its own generator, so adding histograms leaves every other number (and so every other screenshot) as it was.
        grad_rng = np.random.default_rng(index)
        api.log_metric_batch(
            [
                models.LoggedMetrics(
                    experiment_id=sweep.id,
                    run_id=run.id,
                    step=step,
                    metrics={
                        "loss/train": float(train_loss[step]),
                        "loss/val": float(val_loss[step]),
                        "acc/val": float(val_acc[step]),
                    },
                    histograms={_GRAD_KEY: _gradient_norms(step, config.convergence_rate, grad_rng)},
                    timestamp_utc=_T0.add(hours=index, minutes=step),
                )
                for step in range(_N_STEPS)
            ]
        )
        # Finished, as a real sweep is by the time anyone screenshots it -- with fixed end times, so the "Status"
        # column is the same on every render.
        api.finish_run(
            run.id, models.RunStatus.FINISHED, ended_at=_T0.add(hours=index, minutes=_N_STEPS + 7 * index)
        )
        converted = [
            Figure.from_figure(_confusion_matrix(step, rng), _CONFUSION_KEY, step=step).to_artifact(
                artifact_dir, run.id, sweep.id
            )
            for step in _IMAGE_STEPS
        ]
        overlays = [
            Overlay.over(_CONFUSION_KEY, name=name, shapes=shapes, step=step).to_artifact(
                artifact_dir, run.id, sweep.id
            )
            for step in _IMAGE_STEPS
            for name, shapes in _CONFUSION_OVERLAYS.items()
        ]
        pr_curves = [
            PlotlyFigure.from_figure(
                _pr_curve(step, config.convergence_rate), _PR_CURVE_KEY, step=step
            ).to_artifact(artifact_dir, run.id, sweep.id)
            for step in _IMAGE_STEPS
        ]
        api.log_artifact_batch([*converted, *overlays, *pr_curves])

    # Kept separate from `sweep` (which every other scene charts and forks personal views off of) so
    # the PERSONAL_VIEWS scene's own view picker only ever shows what it creates itself. Named
    # explicitly (not left to the auto-generated default) so the PERSONAL_VIEWS screenshot stays
    # deterministic rather than showing a different random name on every render.
    baseline_run = api.create_run(models.NewRun(experiment_id=baseline.id, name="baseline", created_at=_T0))
    baseline_steps = np.arange(20)
    baseline_loss = 0.4 + 1.5 * np.exp(-baseline_steps * 0.05) + rng.normal(0, 0.02, 20)
    api.log_metric_batch(
        [
            models.LoggedMetrics(
                experiment_id=baseline.id,
                run_id=baseline_run.id,
                step=int(step),
                metrics={"loss": float(baseline_loss[step]), "loss/val": float(baseline_loss[step]) + 0.1},
                timestamp_utc=_T0.add(minutes=int(step)),
            )
            for step in baseline_steps
        ]
    )
    api.finish_run(baseline_run.id, models.RunStatus.FINISHED, ended_at=_T0.add(minutes=len(baseline_steps)))
    # The server records uploaded artifacts on a background batch (see `BlobArtifactStore`), so
    # they land shortly after the uploads above return.
    store = get_system_data_store(dlboard_app)
    expected = (
        len(_SWEEP) * len(_IMAGE_STEPS) * (2 + len(_CONFUSION_OVERLAYS))
    )  # a picture, its overlays, a PR curve
    deadline = time.monotonic() + _ARTIFACT_INGEST_TIMEOUT_S
    while len(list(store.fetch_artifacts(experiment_id=sweep.id, run_ids=None))) < expected:
        assert time.monotonic() < deadline, "the demo artifacts were never recorded"
        time.sleep(0.2)
    try:
        yield Demo(
            live_server_url,
            main.id,
            sweep.id,
            baseline.id,
            _seed_pins_and_comparison(store, main.id),
            n_projects=3,
            n_experiments=3,
        )
    finally:
        monkeypatch.undo()


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    """A fixed, animation-free, dark-mode window in UTC so every machine frames the same page (a date axis included)."""
    return {
        **browser_context_args,
        "timezone_id": "UTC",
        "viewport": _VIEWPORT,
        "device_scale_factor": 1,
        "color_scheme": "dark",
        "reduced_motion": "reduce",
    }


def _open_charted_experiment(page: Page, demo: Demo) -> None:
    """
    Open the demo experiment with its panels generated, whichever scene got here first.

    Panels persist in the shared database, and the button only exists while there are none.
    """
    page.goto(f"{demo.url}/experiment/{demo.experiment_id}")
    expect(page.locator(f"#{PAGE_EXPERIMENT_ID}")).to_be_visible()
    button = page.get_by_role("button", name="Auto-generate charts")
    if button.count():
        button.click()
        page.get_by_role("button", name=re.compile(r"^Add all \d")).click()
        # Auto-generating from the shared page branches into a view of your own (see `save_page`),
        # and the panels render a beat before that branch's own second round trip -- sync_view_after_edit
        # reacting to the first callback's own `STATE_PAGE_STORAGE` write -- lands and updates the view
        # picker and URL. Without waiting for it here, a screenshot can land in that gap and flakily
        # show "Shared view" instead of the branched view's name, depending on nothing but timing.
        expect(page).to_have_url(re.compile(r"\?view=\d+$"))
        # That branch also asks whether to keep the view (#735), which isn't part of what these images
        # document: the `fork_modal` fixture answers it; wait for it to be gone.
        expect(page.get_by_role("dialog", name="Saved to a new view of your own")).to_be_hidden()


def _open_view(
    page: Page, demo: Demo, dlboard_app: Dash, name: str, charts: list[models.ChartInstance[Any, Any]]
) -> None:
    """
    Open a view of the demo experiment of its own, a panel of `charts`.

    So no other scene's panels (or the personal view auto-generating charts branches into) change what a shot of one
    chart photographs.
    """
    store = get_system_data_store(dlboard_app)
    owner = store.get_or_create_user(models.Principal.unverified("demo"))
    view = store.create_view(
        BasicExperimentPage,
        models.NewPage[Any, Any](
            experiment_id=demo.experiment_id,
            owner_id=owner.id,
            name=name,
            panels=[models.PanelInstance[Any, Any](name="Sweep", charts=charts)],
        ),
    )
    page.goto(f"{demo.url}/experiment/{demo.experiment_id}?view={view.id}")


def _sweep_runs(dlboard_app: Dash, demo: Demo) -> dict[str, models.RunId]:
    """The demo sweep's runs' ids, by name."""
    store = get_system_data_store(dlboard_app)
    return {
        run.name: run.id for run in store.get_runs(demo.experiment_id, limit=None, run_ids=None) if run.name
    }


def _wait_for_artifacts(dlboard_app: Dash, demo: Demo, key: str, count: int) -> None:
    """Until the server has recorded `count` artifacts of `key`: it records uploads on a background batch."""
    store = get_system_data_store(dlboard_app)
    deadline = time.monotonic() + _ARTIFACT_INGEST_TIMEOUT_S
    while (
        len(
            [a for a in store.fetch_artifacts(experiment_id=demo.experiment_id, run_ids=None) if a.key == key]
        )
        < count
    ):
        assert time.monotonic() < deadline, f"the demo's {key} artifacts were never recorded"
        time.sleep(0.2)


def _stage(shot: DocScreenshot, page: Page, demo: Demo, dlboard_app: Dash) -> Page | Locator:  # noqa: C901, PLR0911, PLR0912, PLR0915 -- one case per screenshot, kept exhaustive
    """Drive the real UI to `shot`'s state, and return what to photograph."""
    match shot:
        case DocScreenshot.HOME:
            page.goto(demo.url)
            expect(page.locator(".project-card")).to_have_count(demo.n_projects)
            return page
        case DocScreenshot.HOME_LIGHT:
            page.goto(demo.url)
            expect(page.locator(".project-card")).to_have_count(demo.n_projects)
            page.get_by_role("button", name="Toggle light/dark mode").click()
            expect(page.locator("html")).to_have_attribute("data-mantine-color-scheme", "light")
            page.mouse.move(0, _VIEWPORT["height"] - 1)  # off the toggle, so it isn't shown hovered
            return page
        case DocScreenshot.PROJECT:
            page.goto(f"{demo.url}/project/{demo.project_id}")
            expect(page.locator(".experiment-card")).to_have_count(demo.n_experiments)
            return page
        case DocScreenshot.RETENTION:
            page.goto(f"{demo.url}/project/{demo.project_id}?tab={retention.RETENTION_TAB}")
            # What a rule would delete, in the form alone: saving it would change the demo every other shot reads.
            page.locator(f"#{retention.KIND_ID}").click()
            page.get_by_role("option", name="The newest runs").click()
            page.locator(f"#{retention.AMOUNT_ID}").fill("3")
            page.locator(f"#{retention.PREVIEW_BUTTON_ID}").click()
            expect(page.locator(f"#{retention.PREVIEW_ID}")).to_contain_text("it would delete")
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return page.locator(f"#{PROJECT_TABS_ID}")  # the tab, and where it is on the page (#615)
        case DocScreenshot.JUMP_PALETTE:
            page.goto(demo.url)
            expect(page.locator(".project-card")).to_have_count(demo.n_projects)
            page.keyboard.press("Control+K")
            page.locator("#jump-select").press_sequentially("lr")
            # Highlighted as Enter would take it, a moment after it is listed: not before, or the shot is a frame early (#638).
            expect(page.get_by_role("option", name=_EXPERIMENT_NAME)).to_have_attribute(
                "data-combobox-selected", "true"
            )
            return page
        case DocScreenshot.EXPERIMENT_CHARTS:
            _open_charted_experiment(page, demo)
            expect(page.locator(".dl-panel-body svg").first).to_be_visible()
            page.mouse.move(
                0, _VIEWPORT["height"] - 1
            )  # off the last panel, so its hover controls aren't shown
            return page
        case DocScreenshot.IMAGE_SERIES:
            _open_charted_experiment(page, demo)
            page.get_by_role("tab", name=AutoTab.ARTIFACTS).click()
            page.get_by_text(f"samples{ARTIFACT_PANEL_SUFFIX}").click()
            panel = page.locator(".dl-panel-body", has=page.locator("img"))
            expect(panel).to_be_visible()
            # Only pictures that have a source: an image chart's enlarged view is kept in the page with no picture yet.
            page.wait_for_function(
                "[...document.images].filter((i) => i.getAttribute('src')).every((i) => i.complete && i.naturalWidth > 0)"
            )
            legend = panel.locator(".dl-layer-legend").first
            legend.get_by_role("button", name="Layers").click()  # it starts folded to its title
            expect(
                legend.locator(".dl-layer-classes .dl-class").first
            ).to_be_visible()  # the layers are drawn, and the legend lists what they hold
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.IMAGE_VIEWER:
            _open_charted_experiment(page, demo)
            page.get_by_role("tab", name=AutoTab.ARTIFACTS).click()
            page.get_by_text(f"samples{ARTIFACT_PANEL_SUFFIX}").click()
            page.locator(".dl-image-series-thumb").first.click()
            dialog = page.get_by_role("dialog")
            viewer = dialog.locator(".dl-image-series-viewer")
            expect(viewer).to_be_visible()
            page.wait_for_function(
                "[...document.querySelectorAll('[role=dialog] img')].filter((i) => i.getAttribute('src')).every((i) => i.complete && i.naturalWidth > 0)"
            )
            viewer.get_by_role("button", name="Layers").click()  # it starts folded to its title
            expect(viewer.locator(".dl-layer-classes .dl-class").first).to_be_visible()
            page.mouse.move(
                0, _VIEWPORT["height"] - 1
            )  # off the picture, so its controls aren't shown hovered
            return dialog  # not the page, whose backdrop shows whatever the earlier scenes left behind it
        case DocScreenshot.CHART_EDITOR:
            _open_charted_experiment(page, demo)
            chart = page.locator(".dl-chart-item").first
            chart.hover()
            chart.get_by_role("button", name="Edit chart").click()
            expect(page.get_by_role("complementary", name="Chart settings")).to_be_visible()
            expect(
                chart.locator(".dl-chart-draft svg").first
            ).to_be_visible()  # drawn in its own card, as it would be saved
            page.mouse.move(0, _VIEWPORT["height"] - 1)  # off the chart, so its hover controls aren't shown
            return page.locator(
                ".dl-experiment-body"
            )  # not the header, whose view picker is named for the scenes before this
        case DocScreenshot.PERSONAL_VIEWS:
            # A dedicated experiment, untouched by any other scene, so this view picker only ever
            # shows what this scene itself creates. Saved as a view *before* generating any charts
            # (while it's still an empty copy of the shared page) and populated from inside it --
            # already owning it by then, so that edit lands in place instead of branching again.
            page.goto(f"{demo.url}/experiment/{demo.baseline_experiment_id}")
            expect(page.locator(f"#{PAGE_EXPERIMENT_ID}")).to_be_visible()
            page.get_by_role("button", name="View actions").click()
            page.get_by_role("menuitem", name="Duplicate this view…").click()
            page.get_by_role("textbox", name="View name").fill("Just the loss curve")
            page.get_by_role("button", name="Duplicate").click()
            expect(page).to_have_url(re.compile(r"\?view=\d+$"))
            view_select = page.get_by_role("textbox", name="View", exact=True)
            expect(view_select).to_have_value("Just the loss curve")
            page.get_by_role("button", name="Auto-generate charts").click()
            page.get_by_role("button", name=re.compile(r"^Add all \d")).click()
            expect(page.locator(".dl-panel-body svg").first).to_be_visible()
            view_select.click()
            expect(page.get_by_role("option", name="Shared view", exact=True)).to_be_visible()
            return page
        case DocScreenshot.NOTES:
            # A second user has to exist before the drawer opens, so "Mention people..." has someone
            # besides "demo" (the pinned logged-in user) to offer.
            store = get_system_data_store(dlboard_app)
            jordan = store.get_or_create_user(models.Principal.unverified("jordan"))
            page.goto(f"{demo.url}/experiment/{demo.experiment_id}")
            expect(page.locator(f"#{PAGE_EXPERIMENT_ID}")).to_be_visible()
            page.get_by_role("button", name=re.compile("^Notes")).click()
            drawer = page.get_by_role("dialog", name="Notes")
            thread = drawer.locator(f"#{NOTES_THREAD_ID}")
            drawer.get_by_role("textbox", name="Note").fill(
                "Val accuracy stalls after step 40 on the smallest batch size -- can you take a look?"
            )
            drawer.get_by_placeholder("About runs…").click()
            page.get_by_role("option", name=_SWEEP[-1].name).click()
            page.keyboard.press(
                "Escape"
            )  # closes the (unportalled) run dropdown, still covering the field below
            drawer.get_by_placeholder("Mention people…").click()
            page.get_by_role("option", name="jordan").click()
            page.keyboard.press("Escape")  # closes the (unportalled) mentions dropdown, still covering Post
            drawer.get_by_role("button", name="Post").click()
            expect(thread.get_by_text("Val accuracy stalls")).to_be_visible()
            # Seeded straight through the store, the way a colleague's reply arrives for real --
            # the drawer's own live poll picks it up without a reload.
            store.add_comment(
                models.NewComment(
                    experiment_id=demo.experiment_id,
                    author_id=jordan.id,
                    body="Grad norms spike right there -- looks like warmup, not a real plateau.",
                )
            )
            expect(thread.get_by_text("Grad norms spike")).to_be_visible(timeout=10_000)
            return drawer
        case DocScreenshot.TABLE_CHART:
            table = models.ChartInstance[Any, Any](
                chart_type="table",
                parameters={
                    "show_hparams": ["lr", "batch_size"],
                    "show_metrics": ["loss/val", "acc/val"],
                    "show_artifacts": [_CONFUSION_KEY],
                },
            )
            _open_view(page, demo, dlboard_app, "Run table", [table])
            panel = page.locator(".dl-panel-body", has=page.locator(".ag-root-wrapper"))
            expect(panel.locator(".ag-center-cols-container .ag-row")).to_have_count(len(_SWEEP))
            expect(panel.locator(".ag-cell img")).to_have_count(len(_SWEEP))
            page.wait_for_function(
                "[...document.querySelectorAll('.ag-cell img')].every(i => i.complete && i.naturalWidth > 0)"
            )
            return panel
        case DocScreenshot.HISTOGRAM_CHART:
            heatmap = models.ChartInstance[Any, Any](
                chart_type="histogram",
                parameters={"key": _GRAD_KEY, "display": "heatmap", "height": 130, "width": 760},
            )
            _open_view(page, demo, dlboard_app, "Gradients", [heatmap])
            panel = page.locator(".dl-panel-body", has=page.locator(".dl-histogram"))
            expect(panel.locator(".heatmaplayer image")).to_have_count(len(_SWEEP))
            return panel
        case DocScreenshot.PLOTLY_CHART:
            # Every run's PR curve in one figure, scrubbed to the last step (it opens at the first, as an image chart does),
            # where they differ.
            curves = models.ChartInstance[Any, Any](
                chart_type="plotly",
                parameters={"key": _PR_CURVE_KEY, "combine_runs": True, "height": 380, "width": 640},
            )
            _open_view(page, demo, dlboard_app, "PR curves", [curves])
            panel = page.locator(".dl-panel-body", has=page.locator(".js-plotly-plot"))
            expect(panel.locator(".scatterlayer .trace")).to_have_count(len(_SWEEP))
            slider = panel.get_by_role("slider")
            slider.press("End")
            expect(slider).to_have_attribute("aria-valuenow", str(_IMAGE_STEPS[-1]))
            page.mouse.move(
                0, _VIEWPORT["height"] - 1
            )  # off the figure, so its mode bar and hover label aren't shown
            slider.blur()  # nor the slider's focus ring
            return panel
        case DocScreenshot.HPARAM_CHARTS:
            # Which learning rate won, two ways: a point per run, and a line per run across its hyperparameters.
            scatter = models.ChartInstance[Any, Any](
                chart_type="scatter",
                parameters={"x": "lr", "y": "loss/val", "x_scale": "log", "height": 340, "width": 520},
            )
            parallel = models.ChartInstance[Any, Any](
                chart_type="parallel_coordinates",
                parameters={"metric": "loss/val", "height": 340, "width": 620},
            )
            _open_view(page, demo, dlboard_app, "Hyperparameters", [scatter, parallel])
            panel = page.locator(".dl-panel-body")
            expect(panel.locator(".js-plotly-plot")).to_have_count(2)
            expect(panel.locator(".scatterlayer .point")).to_have_count(len(_SWEEP))
            expect(panel.locator(".parcoords .axis")).not_to_have_count(0)
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.GROUPED_LINE_CHART:
            # The sweep's runs grouped by batch size (the two at 64 make a band), smoothed, on a log axis.
            grouped = models.ChartInstance[Any, Any](
                chart_type="line",
                parameters={
                    "column": "loss/val",
                    "x_axis": "step",
                    "group_by": "batch_size",
                    "smoothing": 0.6,
                    "y_scale": "log",
                    "height": 360,
                    "width": 760,
                },
            )
            _open_view(page, demo, dlboard_app, "By batch size", [grouped])
            panel = page.locator(".dl-panel-body", has=page.locator(".js-plotly-plot"))
            expect(panel.locator(".scatterlayer .trace")).not_to_have_count(0)
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.CONSOLE_CHART:
            api = BasicDlboardAPI(demo.url)
            runs = _sweep_runs(dlboard_app, demo)
            # A folder a run, as the client ships a run's chunks: each is written to its step's file name.
            for config in _SWEEP:
                with tempfile.TemporaryDirectory() as scratch:
                    api.log_artifact_batch(
                        [
                            ConsoleChunk(data=chunk, step=step).to_artifact(
                                Path(scratch), runs[config.name], demo.experiment_id
                            )
                            for step, chunk in enumerate(_console_output(config))
                        ]
                    )
            _wait_for_artifacts(dlboard_app, demo, CONSOLE_KEY, 2 * len(_SWEEP))
            console = models.ChartInstance[Any, Any](chart_type="console", parameters={"height": 300})
            _open_view(page, demo, dlboard_app, "Console", [console])
            panel = page.locator(".dl-panel-body")
            expect(panel.get_by_text("checkpoint saved").first).to_be_visible()
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.SYSTEM_METRICS:
            api = BasicDlboardAPI(demo.url)
            runs = _sweep_runs(dlboard_app, demo)
            api.log_metric_batch(
                [
                    sample
                    for index, config in enumerate(_SWEEP)
                    for sample in _system_samples(index, demo.experiment_id, runs[config.name])
                ]
            )
            charts = [
                models.ChartInstance[Any, Any](
                    chart_type="series_band",
                    parameters={
                        "metrics": [f"{metric}/*"],
                        "every_value": True,
                        "grid": 200,
                        "runs": 2,
                        "height": 240,
                        "width": 560,
                    },
                )
                for metric in ("system/hw.gpu.utilization/gpu0", "system/process.memory.usage")
            ]
            _open_view(page, demo, dlboard_app, "System", charts)
            panel = page.locator(".dl-panel-body")
            expect(panel.locator(".scatterlayer .trace")).to_have_count(2 * 2 * 5)
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.RUN_TAGS:
            # The sweep tagged as a whole and its best run singled out; one more run selected, being tagged from the
            # bar's box, which offers the project's tags as they are typed.
            store = get_system_data_store(dlboard_app)
            owner = store.get_or_create_user(models.Principal.unverified("demo"))
            runs = _sweep_runs(dlboard_app, demo)
            store.tag_runs(frozenset(runs.values()), frozenset({"sweep-3"}), owner)
            store.tag_runs(frozenset({runs["lr=1e-3"]}), frozenset({"best"}), owner)
            page.goto(f"{demo.url}/experiment/{demo.experiment_id}")
            rows = page.locator(f"#{NAVBAR_HPARAM_DATATABLE_ID} .ag-center-cols-container .ag-row")
            expect(page.locator(f"#{NAVBAR_HPARAM_DATATABLE_ID} .dl-run-tag")).to_have_count(len(_SWEEP) + 1)
            # The sidebar dragged wider, as anyone reading tags would: at its default width they are cut short.
            handle = page.locator(f"#{NAVBAR_RESIZE_HANDLE_ID}").bounding_box()
            assert handle is not None
            page.mouse.move(handle["x"] + 3, handle["y"] + 100)
            page.mouse.down()
            page.mouse.move(handle["x"] + 243, handle["y"] + 100, steps=8)
            page.mouse.up()
            # What the list holds, not the list itself, which fills the sidebar's height.
            run_list = page.locator(f"#{NAVBAR_RUN_LIST_ID} > *").first
            page.wait_for_function(
                f"document.getElementById('{NAVBAR_RUN_LIST_ID}').getBoundingClientRect().width > 500"
            )
            rows.filter(has_text="lr=3e-3").locator(".ag-selection-checkbox input").check()
            page.locator(f"#{bar_id(RunListSurface.EXPERIMENT)}").get_by_role("button", name="Tags").click()
            page.get_by_placeholder("Tag name").fill("b")
            page.get_by_role("option", name="best").click()
            expect(page.get_by_role("option", name="best")).to_have_count(0)
            expect(page.get_by_role("button", name="Add", exact=True)).to_be_visible()
            return run_list
        case DocScreenshot.BAR_CHART:
            # Each run's latest validation loss, a group of bars per batch size: the two runs at 64 stand side by side.
            bars = models.ChartInstance[Any, Any](
                chart_type="bar",
                parameters={"metrics": ["loss/val"], "x_axis": "batch_size", "height": 300, "width": 560},
            )
            _open_view(page, demo, dlboard_app, "Bars", [bars])
            panel = page.locator(".dl-panel-body")
            expect(panel.locator(".recharts-bar-rectangle path")).to_have_count(len(_SWEEP))
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.LINE_CHART_METRICS:
            # Both losses of every run on one chart: a color per loss, and a dash per run.
            losses = models.ChartInstance[Any, Any](
                chart_type="line",
                parameters={"metrics": ["loss/*"], "x_axis": "step", "height": 300, "width": 620},
            )
            _open_view(page, demo, dlboard_app, "Losses", [losses])
            panel = page.locator(".dl-panel-body")
            expect(panel.locator(".recharts-line")).to_have_count(2 * len(_SWEEP))
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.RUN_CONTEXT_CHART:
            context = models.ChartInstance[Any, Any](chart_type="run_context", parameters={})
            _open_view(page, demo, dlboard_app, "Run context", [context])
            panel = page.locator(".dl-panel-body", has=page.locator(".ag-root-wrapper"))
            expect(panel.locator(".ag-center-cols-container .ag-row").first).to_be_visible()
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.FILE_LIST:
            api = BasicDlboardAPI(demo.url)
            runs = _sweep_runs(dlboard_app, demo)
            # Each run's checkpoints, as a training loop saves them: one at each evaluation, and its best.
            for config in _SWEEP:
                with tempfile.TemporaryDirectory() as scratch:
                    files: list[File] = []
                    for step in (20, 40):
                        path = Path(scratch) / f"epoch_{step}.ckpt"
                        path.write_bytes(b"\0" * (1 << 10) * (step + 7))
                        files.append(
                            File(
                                key=f"checkpoints/epoch_{step}.ckpt",
                                path=path,
                                kind=FileKind.CHECKPOINT,
                                step=step,
                            )
                        )
                    api.log_artifact_batch(
                        [
                            file.to_artifact(Path(scratch), runs[config.name], demo.experiment_id)
                            for file in files
                        ]
                    )
            _wait_for_artifacts(dlboard_app, demo, "checkpoints/epoch_40.ckpt", len(_SWEEP))
            listed = models.ChartInstance[Any, Any](
                chart_type="files", parameters={"key_prefix": "checkpoints/", "width": 640}
            )
            _open_view(page, demo, dlboard_app, "Checkpoints", [listed])
            panel = page.locator(".dl-panel-body", has=page.locator(".ag-root-wrapper"))
            expect(panel.locator(".ag-center-cols-container .ag-row")).to_have_count(2 * len(_SWEEP))
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.SERIES_BAND:
            api = BasicDlboardAPI(demo.url)
            runs = _sweep_runs(dlboard_app, demo)
            api.log_metric_batch(
                [
                    sample
                    for index, config in enumerate(_SWEEP)
                    for sample in _per_class_accuracy(index, config, demo.experiment_id, runs[config.name])
                ]
            )
            band = models.ChartInstance[Any, Any](
                chart_type="series_band",
                parameters={"metrics": ["acc/class_#"], "runs": 2, "height": 300, "width": 640},
            )
            _open_view(page, demo, dlboard_app, "Per class", [band])
            panel = page.locator(".dl-panel-body", has=page.locator(".js-plotly-plot"))
            expect(panel.locator(".scatterlayer .trace")).not_to_have_count(0)
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.GIT_DIFF_CHART:
            # The last run of the sweep started from a tree with a fix not yet committed: what it changed, as `init` uploads it.
            api = BasicDlboardAPI(demo.url)
            run_id = _sweep_runs(dlboard_app, demo)[_SWEEP[-1].name]
            with tempfile.TemporaryDirectory() as scratch:
                api.log_artifact_batch(
                    [Diff(data=_UNCOMMITTED.encode()).to_artifact(Path(scratch), run_id, demo.experiment_id)]
                )
            _wait_for_artifacts(dlboard_app, demo, RUN_CONTEXT_DIFF_KEY, 1)
            diff = models.ChartInstance[Any, Any](chart_type="git_diff", parameters={"width": 720})
            _open_view(page, demo, dlboard_app, "Changes", [diff])
            panel = page.locator(".dl-panel-body", has=page.locator(".dl-diff-file"))
            expect(panel.locator(".dl-diff-file")).to_have_count(2)
            page.mouse.move(0, _VIEWPORT["height"] - 1)
            return panel
        case DocScreenshot.COMPARISON:
            page.goto(f"{demo.url}/comparison/{demo.comparison_id}")
            # Every run of the sweep and the baseline, in one chart: five lines.
            expect(page.locator(".dl-panel-body .recharts-line-curve")).to_have_count(len(_SWEEP) + 1)
            return page
        case DocScreenshot.RUN_COMPARE:
            page.goto(f"{demo.url}/experiment/{demo.experiment_id}")
            expect(page.locator(f"#{PAGE_EXPERIMENT_ID}")).to_be_visible()
            rows = page.locator(f"#{NAVBAR_HPARAM_DATATABLE_ID} .ag-center-cols-container .ag-row")
            expect(rows.first).to_be_visible()
            for index in range(min(rows.count(), MAX_COMPARED_RUNS)):
                rows.nth(index).locator(".ag-selection-checkbox input").check()
            page.locator(f"#{bar_id(RunListSurface.EXPERIMENT)}").get_by_role(
                "button", name="Compare", exact=True
            ).click()
            page.get_by_role("menuitem", name="Diff side by side").click()
            dialog = page.get_by_role("dialog", name="Compare runs")
            # Differences only: the sweep varies the learning rate and batch size, and every run ends at its own metrics.
            expect(dialog.locator(".ag-center-cols-container .ag-row")).not_to_have_count(0)
            expect(dialog.locator(".dl-compare-changed").first).to_be_visible()
            return dialog


def _dialog_window(dialog: Locator, size: tuple[int, int] | None) -> FloatRect:
    """
    A window of whole pixels inside `dialog`, centred on it: `size`, or as much as is sure to fit inside it.

    A dialog's edges fall between pixels, and the column it only partly covers shows through to the blurred page behind
    it, whatever that page is drawing. Where they fall depends on the machine: a CI runner drew the image viewer a
    fraction of a pixel wider at each edge, centred on the same point, and so a clip of the pixels it covered was a pixel
    bigger all round (#426). A window of a fixed size centred on the dialog is the same picture either way.
    """
    box = dialog.bounding_box()
    assert box is not None
    width, height = size or (math.floor(box["width"]) - 2, math.floor(box["height"]) - 2)
    left = round(box["x"] + box["width"] / 2 - width / 2)
    top = round(box["y"] + box["height"] / 2 - height / 2)
    return {"x": left, "y": top, "width": width, "height": height}


def _stable_screenshot(target: Page | Locator, *, window: Callable[[], FloatRect] | None = None) -> bytes:
    """
    Photograph `target` (just `window` of it, if given) until two consecutive captures are byte-identical.

    Chart animations and live-update re-renders are JavaScript, so `animations="disabled"` can't
    stop them; waiting for a fixed point does.
    """
    previous: bytes | None = None
    for _ in range(_STABLE_ATTEMPTS):
        if window is not None:
            current = cast("Locator", target).page.screenshot(
                clip=window(), animations="disabled", caret="hide"
            )
        else:
            current = target.screenshot(animations="disabled", caret="hide")
        if current == previous:
            return current
        previous = current
        time.sleep(0.3)
    msg = "the page never stopped changing"
    raise AssertionError(msg)


def _matches_committed(shot: DocScreenshot, png: bytes) -> bool:
    """Compare against the committed image, writing the fresh render and a diff for CI to upload if not."""
    fresh = np.asarray(PILImage.open(io.BytesIO(png)).convert("RGB"), dtype=int)
    differing = None
    if shot.path.exists():
        committed = np.asarray(PILImage.open(shot.path).convert("RGB"), dtype=int)
        if committed.shape == fresh.shape:
            differing = (
                # pyrefly: ignore [unknown-variable-type]
                np.abs(fresh - committed).max(axis=2) > _CHANNEL_TOLERANCE
            )
            if differing.mean() <= _MAX_DIFFERING_PIXEL_FRACTION:
                return True
    for subdir in ("actual", "diff"):
        (DIFFS_DIR / subdir).mkdir(parents=True, exist_ok=True)
    (DIFFS_DIR / "actual" / shot.path.name).write_bytes(png)
    if differing is not None:
        PILImage.fromarray(
            # pyrefly: ignore [unknown-argument-type]
            (differing * 255).astype(np.uint8)
        ).save(DIFFS_DIR / "diff" / shot.path.name)
    return False


@pytest.mark.screenshots
@pytest.mark.parametrize("shot", list(DocScreenshot))
def test_doc_screenshot(  # noqa: PLR0913 -- one fixture per thing the render needs to be reproducible
    shot: DocScreenshot,
    page: Page,
    demo: Demo,
    dlboard_app: Dash,
    console_errors: list[str],
    screenshot_mode: ScreenshotMode,
) -> None:
    """The committed docs image for `shot` is what the app renders today (or is rewritten to be)."""
    # Freeze the browser's `Date.now` at the server's frozen `_NOW`, so client-side relative times agree with it: the
    # live poll stamps each fetch with that time, and a label reading it against a clock that kept running said "Fetched
    # 2s ago" whenever a shot came late (#456). Timers are untouched (no fake timers: Playwright's `page.clock` stalls
    # the page's own rendering), and nothing a shot shows reads `Date.now` to move.
    page.add_init_script(
        f"(() => {{ const frozen = {int(_NOW.timestamp() * 1000)}; Date.now = () => frozen; }})()"
    )
    target = _stage(shot, page, demo, dlboard_app)
    shown: list[str] = target.locator("[data-chart-type]").evaluate_all(
        "els => els.map((el) => el.dataset.chartType)"
    )
    assert _CHARTS_SHOWN.get(shot, frozenset()) <= set(shown)
    page.evaluate("document.fonts.ready")  # a late-swapping web font would otherwise reflow mid-capture
    # Checked, a dialog is photographed at the size it was committed at, so a dialog drawn a little wider still matches.
    committed: tuple[int, int] | None = None
    if shot.path.exists() and screenshot_mode is ScreenshotMode.CHECK:
        with PILImage.open(shot.path) as image:
            committed = image.size
    window = (
        functools.partial(_dialog_window, cast("Locator", target), committed)
        if shot in _DIALOG_SHOTS
        else None
    )
    png = _stable_screenshot(target, window=window)
    assert console_errors == []
    match screenshot_mode:
        case ScreenshotMode.UPDATE:
            IMAGES_DIR.mkdir(parents=True, exist_ok=True)
            shot.path.write_bytes(png)
        case ScreenshotMode.CHECK:
            assert _matches_committed(shot, png), (
                f"{shot.path.relative_to(REPO_ROOT)} is stale or missing. Re-run with --screenshots=update and "
                f"commit (CI also uploads the fresh render, screenshot-diffs/actual/, as the `doc-screenshots` artifact)."
            )


def test_every_chart_type_has_a_screenshot() -> None:
    """A chart plugin without one could be drawn wrong, or not at all, and nothing would see it (each shot checks it drew them)."""
    shown = {chart_type for types in _CHARTS_SHOWN.values() for chart_type in types}

    assert {chart_type.name for chart_type in builtin_chart_types()} - shown == set()


def test_doc_images_are_referenced_and_accounted_for() -> None:
    """Every screenshot is embedded in some doc, and no stray image sits in `docs/images/`."""
    docs = "\n".join(
        path.read_text() for path in [REPO_ROOT / "README.md", *(REPO_ROOT / "docs").rglob("*.md")]
    )
    assert [shot for shot in DocScreenshot if f"images/{shot.value}.png" not in docs] == []
    known = {shot.path.name for shot in DocScreenshot}
    assert {path.name for path in IMAGES_DIR.glob("*.png")} <= known


@pytest.mark.parametrize(
    ("rows", "cols", "delta", "matches"),
    [
        (slice(0, 1), slice(0, 3), 100, True),
        (slice(None), slice(None), 5, True),
        (slice(0, 4), slice(0, 4), 12, True),
        (slice(0, 4), slice(0, 4), 40, False),
        (slice(0, 8), slice(0, 8), 100, False),
    ],
    ids=[
        "a-stray-antialiased-pixel-or-two",
        "faint-noise-everywhere",
        "a-scaled-image-resampled-another-way",
        "a-few-pixels-of-a-changed-colour",
        "a-changed-digit",
    ],
)
def test_the_screenshot_check_tolerates_rendering_noise_but_not_a_changed_word(  # noqa: PLR0913 -- one parameter per axis of the render being compared
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: slice,
    cols: slice,
    delta: int,
    *,
    matches: bool,
) -> None:
    def png(pixels: np.ndarray[Any, Any]) -> bytes:
        buffer = io.BytesIO()
        PILImage.fromarray(pixels.astype(np.uint8)).save(buffer, format="PNG")
        return buffer.getvalue()

    monkeypatch.setitem(globals(), "IMAGES_DIR", tmp_path)
    monkeypatch.setitem(globals(), "DIFFS_DIR", tmp_path / "diffs")
    committed = np.full((900, 1440, 3), 40, dtype=int)
    DocScreenshot.HOME.path.write_bytes(png(committed))
    fresh = committed.copy()
    fresh[rows, cols] += delta

    assert _matches_committed(DocScreenshot.HOME, png(fresh)) is matches
