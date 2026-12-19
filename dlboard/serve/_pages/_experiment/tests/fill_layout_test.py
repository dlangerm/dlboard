"""A `"fill"` panel's charts, laid out by `_experiment_page_hover.css` in a blank page: no chart is squeezed or overflows."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from dlboard.conftest import OneFrame, props
from dlboard.models import ChartInstance, PanelInstance
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment import _panel_view as panel_view

if TYPE_CHECKING:
    from dlboard.conftest import ScriptPage

LineChart.register(allow_override=True)

_PAGE_CSS = Path(panel_view.__file__).with_name("_experiment_page_hover.css")
_GAP = 20  # Mantine's `lg` spacing, the panel's gap


def _line(width: int | None = None) -> ChartInstance[Any, Any]:
    return ChartInstance(
        chart_type=LineChart.name, parameters={"metrics": ["loss"], "x_axis": "step", "width": width}
    )


@pytest.mark.parametrize(("panel_width", "spanned"), [(350, 1), (500, 1), (900, 2), (1300, 3), (1900, 3)])
def test_a_wide_chart_spans_the_columns_it_draws_across_that_the_panel_has(
    script_page: ScriptPage, panel_width: int, spanned: int
) -> None:
    """A chart three columns wide spans as many as fit, and the charts after it keep a column each, none squeezed."""
    panel = PanelInstance[Any, Any](name="p", layout="fill", charts=[_line(width=1200), _line(), _line()])
    grid = props(panel_view.render_panel_grid(panel, OneFrame(pd.DataFrame())))
    script_page.page.set_viewport_size({"width": 2000, "height": 600})
    script_page.page.add_style_tag(path=_PAGE_CSS)

    widths: list[float] = script_page.page.evaluate(
        """([style, classes, width, gap]) => {
            document.documentElement.style.setProperty("--mantine-spacing-lg", `${gap}px`);
            const panel = document.createElement("div");
            panel.style.width = `${width}px`;
            const grid = panel.appendChild(document.createElement("div"));
            Object.assign(grid.style, style);
            grid.replaceChildren(...classes.map((name) => Object.assign(document.createElement("div"), { className: name })));
            document.body.replaceChildren(panel);
            return [...grid.children].map((item) => item.getBoundingClientRect().width);
        }""",
        [grid["style"], [props(item)["className"] for item in grid["children"]], panel_width, _GAP],
    )

    wide, column, *_ = widths
    assert wide == pytest.approx(spanned * column + (spanned - 1) * _GAP, abs=1)
    assert all(width >= min(400, panel_width) - 1 for width in widths[1:])
    assert wide <= panel_width
