"""Build cloud-map figures without depending on Tkinter."""
from __future__ import annotations

import math
from copy import deepcopy
from pathlib import Path

import matplotlib.tri as mtri
import numpy as np
from matplotlib.colors import LogNorm, Normalize, SymLogNorm
from matplotlib.figure import Figure
from matplotlib.transforms import Bbox

from . import atlas_engine as engine
from .axis_breaks import mark_breaks, panel_cells, parse_breaks
from .current_flow import DEFAULT_ARROW_LENGTH, draw_flow, parse_arrow_length, prepare_flow
from .figure_edits import CloudLayoutEngine
from .font_presets import AXIS_LABEL_SIZE, AXIS_TICK_SIZE, TITLE_SIZE

FIELD_NAME_BY_CODE = engine.FIELD_LABELS_BY_CODE
DOPING_FIELDS = ("code:115", "net_doping", "absolute_net_doping")
SIDE_BY_SIDE = "左右排列"
STACKED = "上下排列"
FILES_AS_ROWS = "每个文件一行，物理量分列"
FILES_AS_COLUMNS = "每个文件一列，物理量分行"
PANEL_LAYOUTS = (SIDE_BY_SIDE, STACKED, FILES_AS_ROWS, FILES_AS_COLUMNS)
MIRROR_MODES = ("自动识别", "左边界", "右边界", "手动坐标")


def figure_dimensions(options, rows, columns):
    if "str_width_mm" in options:
        width, height = float(options["str_width_mm"]) / 25.4, float(options["str_height_mm"]) / 25.4
    else:
        width, height = float(options["panel_width"]) * columns, float(options["panel_height"]) * rows
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        raise ValueError("图尺寸必须大于 0")
    return width, height


def cloud_layout(options):
    pads = {}
    for key, pad in (("subplot_gap_x", "w_pad"), ("subplot_gap_y", "h_pad")):
        value = optional_float(options.get(key, ""))
        if value is not None:
            if not math.isfinite(value) or value < 0:
                raise ValueError("子图间距必须为非负有限数值。")
            pads[pad] = value / 25.4 / 2
    return CloudLayoutEngine(wspace=0, hspace=0, **pads)


def quantity_label(quantity: str) -> str:
    if quantity in DOPING_FIELDS:
        return (r"Absolute net doping (cm$^{-3}$)" if quantity == "absolute_net_doping"
                else r"Net doping (cm$^{-3}$)")
    if quantity in engine.LABELS:
        return engine.LABELS[quantity]
    if quantity.startswith("code:"):
        code = int(quantity.split(":", 1)[1])
        return FIELD_NAME_BY_CODE.get(code, "STR field")
    return quantity


def optional_float(value: str) -> float | None:
    return None if str(value).strip().lower() in ("", "auto", "none") else float(value)


def str_view_ranges(bounds, orientation):
    x = ("x", *bounds[:2])
    y = ("y", *bounds[2:])
    return (y, x) if orientation.startswith("横向") else (x, y)


def resolve_bounds(options, structures):
    x0, x1, y0, y1 = options["bounds"]
    if x0 is None:
        x0 = min(float(structure.x.min()) for structure in structures)
    if x1 is None:
        x1 = max(float(structure.x.max()) for structure in structures)
    if y0 is None:
        y0 = min(float(structure.y.min()) for structure in structures)
    if y1 is None:
        y1 = max(float(structure.y.max()) for structure in structures)
    if x1 <= x0 or y1 <= y0:
        raise ValueError("显示范围的最大值必须大于最小值")
    bounds = (x0, x1, y0, y1)
    return {**options, "bounds": bounds,
            "axis_breaks": options.get("axis_breaks", parse_breaks(options, bounds))}


def panel_layout(options):
    """Return panel order and column count for both the renderer and settings UI."""
    count = len(options["files"])
    quantities = options["quantities"]
    layout = options.get("layout", SIDE_BY_SIDE)
    if layout in (FILES_AS_ROWS, "时间 × 物理量"):
        return [(i, q) for i in range(count) for q in quantities], len(quantities)
    # Keep panels that use the same colorbar adjacent.
    panels = [(i, q) for q in quantities for i in range(count)]
    if layout == SIDE_BY_SIDE:
        return panels, len(panels)
    if layout == STACKED:
        return panels, 1
    if layout in (FILES_AS_COLUMNS, "物理量 × 时间"):
        return panels, count
    if layout == "自由网格":
        return panels, int(options.get("columns", 3))
    raise ValueError("无法识别 STR 子图排列。")


def read_structure(path: Path, options: dict, cache: dict) -> engine.Structure:
    """Reuse parsed source data; apply the requested mirror only for this render."""
    key = (path, path.stat().st_mtime_ns)
    if key not in cache:
        for old_key in [item for item in cache if item[0] == path]:
            del cache[old_key]
        cache[key] = engine.read_structure(path)
    structure = cache[key]
    if options["mirror"]:
        mode = options.get("mirror_mode", MIRROR_MODES[0])
        if mode == "左边界":
            axis = float(structure.x.min())
        elif mode == "右边界":
            axis = float(structure.x.max())
        elif mode == "手动坐标":
            axis = float(options["mirror_x"])
        else:
            axis = engine.infer_mirror_axis(structure, optional_float(options["mirror_x"]))
        if axis is not None:
            return engine.mirror_structure(structure, axis)
    return structure


def field_norm(structures: list[engine.Structure], quantity: str, bounds: tuple,
               overrides: dict):
    """Use the field's shared auto range, then apply its optional overrides."""
    if quantity in DOPING_FIELDS:
        absolute = quantity == "absolute_net_doping"
        source = "code:115" if absolute else quantity
        x0, x1, y0, y1 = bounds
        arrays = []
        for structure in structures:
            nodes = np.unique(structure.triangles)
            inside = ((structure.x[nodes] >= x0) & (structure.x[nodes] <= x1)
                      & (structure.y[nodes] >= y0) & (structure.y[nodes] <= y1))
            data = structure.values[source][nodes[inside]]
            arrays.append(data[np.isfinite(data)])
        data = np.concatenate(arrays)
        if not data.size:
            raise ValueError("净掺杂：当前视野没有有效节点")
        scale = overrides.get("scale", "默认")
        if scale == "默认":
            scale = "log" if absolute else "symlog"
        if absolute:
            data = np.abs(data)
        lower = optional_float(overrides.get("vmin", ""))
        upper = optional_float(overrides.get("vmax", ""))
        floor = optional_float(overrides.get("doping_floor", ""))
        floor = 1e12 if floor is None else floor
        if floor <= 0:
            raise ValueError("净掺杂对数阈值必须大于 0")
        if scale == "log":
            if not absolute:
                raise ValueError("带符号净掺杂请使用 symlog 或 linear 标度")
            lower = floor if lower is None else lower
            maximum = max(float(np.max(data)), lower * 10)
            upper = 10 ** math.ceil(math.log10(maximum)) if upper is None else upper
            if lower <= 0 or upper <= lower:
                raise ValueError("对数色标需要 0 < 下限 < 上限")
            return LogNorm(lower, upper, clip=True)
        extent = max(float(np.max(np.abs(data))), floor)
        lower = (0 if absolute else -extent) if lower is None else lower
        upper = extent if upper is None else upper
        if upper <= lower:
            raise ValueError("上限必须大于下限")
        return (SymLogNorm(floor, vmin=lower, vmax=upper, clip=True)
                if scale == "symlog" else Normalize(lower, upper, clip=True))
    base = engine.color_norm(structures, quantity, bounds)
    if not overrides:
        return base
    scale = overrides.get("scale", "默认")
    if scale == "默认":
        scale = "log" if isinstance(base, LogNorm) else "linear"
    lower = optional_float(overrides.get("vmin", ""))
    upper = optional_float(overrides.get("vmax", ""))
    if scale == "log" and any(value is not None and value <= 0 for value in (lower, upper)):
        raise ValueError("对数色棒上下限必须大于 0。")
    if upper is None:
        upper = base.vmax
    if lower is None:
        lower = base.vmin
    if scale == "log" and (lower is None or lower <= 0 or upper <= 0):
        x0, x1, y0, y1 = bounds
        positive = []
        for structure in structures:
            nodes = np.unique(structure.triangles)
            in_view = ((structure.x[nodes] >= x0) & (structure.x[nodes] <= x1)
                       & (structure.y[nodes] >= y0) & (structure.y[nodes] <= y1))
            data = structure.values[quantity][nodes[in_view]]
            positive.append(data[np.isfinite(data) & (data > 0)])
        positive = np.concatenate(positive)
        if positive.size == 0:
            raise ValueError(f"{quantity}: 当前视野没有正值，无法使用 log 标度")
        if upper <= 0:
            upper = float(np.percentile(positive, engine.PERCENTILE_MAX))
        lower = max(float(np.min(positive)), upper * 1e-5)
    if upper <= lower:
        raise ValueError(f"{quantity}: 色标上限必须大于下限")
    return LogNorm(vmin=lower, vmax=upper, clip=True) if scale == "log" else Normalize(vmin=lower, vmax=upper, clip=True)


def make_figure(options: dict, cache: dict, *, prepared=None, sequence_norms=None,
                temperature_norm=None, frame_color_limits=None, segment_limits_cache=None) -> Figure:
    """Create one combined figure from selected snapshots and quantities."""
    engine.RENDER_STYLE = options["render"]
    engine.CURRENT_CONTOUR_BANDS = int(options["current_bands"])
    engine.TEMPERATURE_CONTOUR_BANDS = int(options["temp_bands"])
    engine.GUIDE_CONTOUR_LINES = int(options["guide_lines"])
    engine.CURRENT_SCALE = options["scale"]
    engine.CURRENT_VMIN = optional_float(options["current_min"])
    engine.CURRENT_VMAX = optional_float(options["current_max"])
    if engine.CURRENT_SCALE == "log" and engine.CURRENT_VMIN is not None and engine.CURRENT_VMIN <= 0:
        engine.CURRENT_VMIN = None
    engine.TEMPERATURE_VMIN = optional_float(options["temp_min"])
    engine.TEMPERATURE_VMAX = optional_float(options["temp_max"])
    engine.PERCENTILE_MAX = float(options["percentile"])

    quantities, files = options["quantities"], options["files"]
    structures = [read_structure(path, options, cache) if prepared is None else prepared[path]
                  for path in files]
    options = resolve_bounds(options, structures)
    bounds = options["bounds"]
    if not options.get("materials_only"):
        for path, structure in zip(files, structures):
            for quantity in quantities:
                source = "code:115" if quantity == "absolute_net_doping" else quantity
                if source not in structure.values:
                    raise ValueError(f"{path.name}: 未保存 {quantity_label(quantity)}，请选择包含该物理量的文件。")
    labels = [engine.snapshot_info(str(path))[1] for path in files]
    if options.get("materials_only", False):
        from .material_renderer import make_material_figure
        figure = make_material_figure(options, structures, labels)
        figure._tonyplot_str_view = str_view_ranges(bounds, options["orientation"])
        return figure
    panels, columns = panel_layout(options)
    if columns < 1:
        raise ValueError("列数必须至少为 1")
    rows = math.ceil(len(panels) / columns)
    width, height = float(options["panel_width"]), float(options["panel_height"])
    if width <= 0 or height <= 0:
        raise ValueError("图尺寸必须大于 0")

    figure = Figure(figsize=figure_dimensions(options, rows, columns), layout=cloud_layout(options))
    figure._tonyplot_structures = dict(zip(map(str, files), structures))
    figure._tonyplot_rotated = rotated = options["orientation"].startswith("横向")
    figure._tonyplot_export_size = tuple(figure.get_size_inches())
    figure._tonyplot_str_view = str_view_ranges(bounds, options["orientation"])
    figure.patch.set_facecolor("white")
    rotated = options["orientation"].startswith("横向")
    flow_fields = [name for name, key in (("total", "current_streamlines"),
                                         ("electron", "electron_direction"),
                                         ("hole", "hole_direction")) if options.get(key)]
    flows = []
    if flow_fields:
        arrow_length = parse_arrow_length(options.get("flow_arrow_length", DEFAULT_ARROW_LENGTH))
        flows = [prepare_flow(structure, path, flow_fields, rotated)
                 for structure, path in zip(structures, files)]
    overlay = options["overlay"]
    cuts = options.get("axis_breaks", {})
    xstyle = options.get("x_break_style", "闪电线")
    ystyle = options.get("y_break_style", "闪电线")
    x0, x1, y0, y1 = bounds
    if rotated:
        xlim, ylim = (y0, y1), (x0, x1)
        xcut, ycut = cuts.get("y"), cuts.get("x")
        xstyle, ystyle = ystyle, xstyle
    else:
        xlim, ylim = (x0, x1), (y1, y0)
        xcut, ycut = cuts.get("x"), cuts.get("y")
    if cuts:
        cells = panel_cells(figure, rows, columns, len(panels), xlim, ylim, xcut, ycut)
    else:
        axes = figure.subplots(rows, columns, squeeze=False)
        for axis in list(axes.flat)[len(panels):]:
            axis.set_visible(False)
        cells = ((index, axis, xlim, ylim, 0, 0, 1, 1)
                 for index, axis in enumerate(list(axes.flat)[:len(panels)]))
    field_settings = options.get("field_settings", {})
    shared_currents = set(quantities) & {"electron", "hole", "total"}
    if len(shared_currents) < 2:
        shared_currents = set()
    norms = sequence_norms if sequence_norms else {
        quantity: field_norm(list(prepared.values()) if prepared is not None else structures, quantity, bounds,
                             {} if quantity in shared_currents else field_settings.get(quantity, {}))
        for quantity in quantities
    }
    if shared_currents and not sequence_norms:
        current_norms = [norms[q] for q in shared_currents]
        norm_type = LogNorm if options["scale"] == "log" else Normalize
        common_norm = norm_type(vmin=min(norm.vmin for norm in current_norms),
                                vmax=max(norm.vmax for norm in current_norms), clip=True)
        for quantity in shared_currents:
            norms[quantity] = common_norm
    if sequence_norms is not None and not sequence_norms:
        sequence_norms.update(norms)
    if temperature_norm is not None:
        norms = {**norms, "temperature": temperature_norm}
    if sequence_norms is not None:
        # Colorbars register callbacks on their norms. Each animation frame owns
        # its artists, including when an exported frame is cleared immediately.
        norms = deepcopy(norms)
    for fields, structures_in_range, limits, percentile, mode, segment_key in frame_color_limits or ():
        if segment_key is not None and segment_key in segment_limits_cache:
            lower, upper = segment_limits_cache[segment_key]
            for field in fields:
                norms[field].vmin, norms[field].vmax = lower, upper
            continue
        norm = norms[fields[0]]
        values = []
        lower, upper = limits
        if mode == "max" and lower is None:
            lower = norm.vmin
        if mode == "min" and upper is None:
            upper = norm.vmax
        if lower is None or upper is None:
            for field in fields:
                source = "code:115" if field == "absolute_net_doping" else field
                data = engine.visible_field_values(structures_in_range, source, bounds)
                values.append(np.abs(data) if field == "absolute_net_doping" else data)
        data = np.concatenate(values) if values else np.empty(0)
        if isinstance(norm, LogNorm):
            data = data[data > 0]
            if any(limit is not None and limit <= 0 for limit in limits):
                raise ValueError("对数色棒上下限必须大于 0。")
            if not data.size and (lower is None or upper is None):
                continue
        lower = float(data.min()) if lower is None else lower
        if upper is None:
            upper = float(data.max() if percentile == 100 else np.percentile(data, percentile))
        if lower >= upper:
            if mode in ("min", "max") and lower > upper:
                raise ValueError("固定色棒边界与当前帧的自动边界交叉。")
            if mode != "min" and limits[1] is None:
                upper = lower * 1.01 if isinstance(norm, LogNorm) else lower + max(abs(lower) * 0.01, 1e-30)
            else:
                lower = upper / 1.01 if isinstance(norm, LogNorm) else upper - max(abs(upper) * 0.01, 1e-30)
        for field in fields:
            norms[field].vmin, norms[field].vmax = lower, upper
        if segment_key is not None:
            segment_limits_cache[segment_key] = (lower, upper)
    colorbar_groups = {}
    for index, ax, pane_xlim, pane_ylim, pane_row, pane_col, pane_rows, pane_cols in cells:
        file_index, quantity = panels[index]
        ax._tonyplot_axis_key = ("str", str(files[file_index]), quantity)
        if pane_row or pane_col:
            ax._tonyplot_axis_key += ("pane", pane_row, pane_col)
        if cuts:
            ax._tonyplot_break_limits = (xcut is not None, ycut is not None)
        structure = structures[file_index]
        if rotated:
            tri = mtri.Triangulation(structure.y, structure.x, structure.triangles)
        else:
            tri = mtri.Triangulation(structure.x, structure.y, structure.triangles)
        field_options = {} if quantity in shared_currents else field_settings.get(quantity, {})
        cmap_key = "temperature_cmap" if quantity == "temperature" else "current_cmap"
        cmap_name = field_options.get("cmap", "默认")
        if cmap_name == "默认":
            cmap_name = options[cmap_key]
        cmap = engine.COLOR_PRESETS[cmap_name]
        bands = field_options.get("bands", "")
        if bands:
            if quantity == "temperature":
                engine.TEMPERATURE_CONTOUR_BANDS = int(bands)
            else:
                engine.CURRENT_CONTOUR_BANDS = int(bands)
        else:
            if quantity == "temperature":
                engine.TEMPERATURE_CONTOUR_BANDS = int(options["temp_bands"])
            else:
                engine.CURRENT_CONTOUR_BANDS = int(options["current_bands"])
        values = (np.abs(structure.values["code:115"]) if quantity == "absolute_net_doping"
                  else structure.values[quantity])
        image = engine.draw_field(ax, tri, values, quantity, cmap, norms[quantity])
        group_key = "shared_current" if quantity in shared_currents else quantity
        group = colorbar_groups.setdefault(group_key, {"axes": [], "image": None, "panels": {}})
        group["axes"].append(ax)
        group["panels"].setdefault(index, []).append(ax)
        group["image"] = image
        ax.set_facecolor("#f8fbfd")
        ax.set_xlim(pane_xlim)
        ax.set_ylim(pane_ylim)
        if rotated:
            ax.set_xlabel("Depth y (µm)", fontsize=AXIS_LABEL_SIZE)
            ax.set_ylabel("Lateral x (µm)", fontsize=AXIS_LABEL_SIZE)
        else:
            ax.set_xlabel("x (µm)", fontsize=AXIS_LABEL_SIZE)
            ax.set_ylabel("Depth y (µm)", fontsize=AXIS_LABEL_SIZE)
        if overlay:
            try:
                if "net_doping" in structure.values:
                    ax.tricontour(tri, structure.values["net_doping"], levels=[0],
                                  colors="white", linewidths=0.7, linestyles="--", zorder=3)
            except ValueError:
                pass
            for region_id in structure.region_triangles:
                engine.plot_region(ax, structure, region_id, None, rotated=rotated)
        visibility = options.get("panel_labels", {}).get((str(files[file_index]), quantity), {})
        if options.get("mesh", False):
            engine.plot_mesh(ax, structure, rotated=rotated, color=options.get("mesh_color", "#334155"))
        if flows:
            draw_flow(ax, flows[file_index], pane_xlim, pane_ylim, options.get("flow_density", "标准"), arrow_length,
                      legend=pane_row == 0 and pane_col == pane_cols - 1)
        ax.xaxis.label.set_visible(options.get("show_x_label", True) and visibility.get("x", True)
                                   and pane_row == pane_rows - 1 and pane_col == 0)
        ax.yaxis.label.set_visible(options.get("show_y_label", True) and visibility.get("y", True)
                                   and pane_row == 0 and pane_col == 0)
        panel_title = labels[file_index]
        if options.get("show_quantity_title", False):
            panel_title += f"\n{quantity_label(quantity)}"
        if pane_row == 0 and pane_col == 0:
            ax.set_title(panel_title, fontsize=TITLE_SIZE, color="#183b56", pad=7)
        ax.tick_params(direction="in", labelsize=AXIS_TICK_SIZE, colors="black", width=0.7)
        if options.get("grid", False):
            ax.grid(True, axis="both", color=options.get("grid_color", "#64748b"), linewidth=0.5, alpha=0.45)
        else:
            ax.grid(False)
        for spine in ax.spines.values():
            spine.set_color("#b8cbd8")
            spine.set_linewidth(0.7)
        if cuts:
            mark_breaks(ax, pane_row, pane_col, pane_rows, pane_cols, xstyle, ystyle)
    all_panel_axes = tuple(tuple(panes) for group in colorbar_groups.values()
                           for panes in group["panels"].values())
    for quantity, group in colorbar_groups.items():
        panel_rows = {index // columns
                      for index, (_file_index, q) in enumerate(panels)
                      if (q in shared_currents if quantity == "shared_current" else q == quantity)}
        row_span = max(panel_rows) - min(panel_rows) + 1
        shrink = 0.78 / row_span if quantity == "shared_current" else 0.78
        colorbar = engine.add_colorbar(
            figure, group["image"], ax=group["axes"],
            label=(r"Current density $J$ (A/cm$^{2}$)" if quantity == "shared_current"
                   else quantity_label(quantity)), shrink=shrink, pad=0.025,
        )
        base_locator = colorbar.ax.get_axes_locator()

        def compact_locator(axis, canvas_renderer, base=base_locator, panel_axes=all_panel_axes):
            box = base(axis, canvas_renderer)
            height = min(max(parent.get_position().y1 for parent in panes)
                         - min(parent.get_position().y0 for parent in panes)
                         for panes in panel_axes) * 0.78
            figure_width, figure_height = axis.figure.get_size_inches()
            width = height * figure_height / figure_width / 20
            return Bbox.from_bounds(box.x0 + (box.width - width) / 2,
                                    box.y0 + (box.height - height) / 2, width, height)

        colorbar.ax.set_box_aspect(None)
        colorbar.ax.set_axes_locator(compact_locator)
        colorbar.ax._tonyplot_colorbar_key = quantity
        colorbar.ax._tonyplot_axis_key = ("colorbar", quantity)
        colorbar.outline.set_edgecolor("#b8cbd8")
    figure.suptitle(files[0].parent.name, fontsize=TITLE_SIZE, color="#183b56")
    return figure
