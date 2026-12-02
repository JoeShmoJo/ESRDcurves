"""Render an alternate Cottage Grove ESRD reference sheet."""

import argparse
from pathlib import Path
import tempfile
from textwrap import fill

from cot_composite import SOURCE, read_recession_hours, run_legacy

import matplotlib.patheffects as effects
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from matplotlib.path import Path as PlotPath
from matplotlib.font_manager import FontProperties
from matplotlib.ticker import MultipleLocator
from matplotlib.transforms import Bbox
import numpy as np
from scipy.spatial import cKDTree


INK = "#102e43"
CURVE = "#176179"
CAPACITY = "#20262c"
ENVELOPE = "#aa462c"
EXAMPLE = "#ac570e"


def same_capacity(rating, spillway):
    """Check for coincident ratings over the supplied spillway elevation range."""
    spillway = spillway.dropna().sort_values("Elev")
    low, high = spillway.Elev.min(), spillway.Elev.max()
    if not rating.Elev.min() <= low < high <= rating.Elev.max():
        return False
    elevations = np.union1d(spillway.Elev, rating.Elev[rating.Elev.between(low, high)])
    return np.allclose(np.interp(elevations, rating.Elev, rating.MaxRel),
                       np.interp(elevations, spillway.Elev, spillway.Release),
                       rtol=0, atol=0.5)


def capacity_clip(rating, x_min, y_min, top):
    """Bound the diagram by the actual rating at each pool elevation."""
    bottom = max(y_min, rating.Elev.min())
    elevations = np.r_[bottom, rating.Elev[rating.Elev.between(bottom, top, inclusive="neither")], top]
    releases = np.interp(elevations, rating.Elev, rating.MaxRel) / 1000
    left = min(x_min, releases.min()) - 1
    return PlotPath(np.vstack(([left, bottom], np.column_stack((releases, elevations)),
                               [left, top], [left, bottom])), closed=True)


def plot_panel(ax, result, inflow, detail, code):
    curves = result["dfInflowPlot" if inflow else "dfPlotROC"]
    config = result["param_dict"]
    if code == "COT":
        if inflow and detail:
            curves = result.get("dfInOutElev", curves).loc[1000:10000, curves.columns]
        x_limits, y_limits = ((1, 10), (794, 803)) if detail else ((0, 45), (790, 804))
    else:
        x_limits = (config["X_Min"] / 1000, config["X_Max"] / 1000)
        y_limits = (config["Y_Min"], config["Y_Max"])
        if detail:
            low, high = x_limits
            x_limits = (low, low + 0.8 * (high - low))
    rating = result["dfResv"].sort_values("Elev")
    envelope = result["dfSurchargeCurve"]
    overlays = result["curve_dfs"] if isinstance(result["curve_dfs"], dict) else {}
    spillway = next((curve for name, curve in overlays.items()
                     if name.casefold() == "spillway only"), None)
    spillway_only = spillway is not None and same_capacity(rating, spillway)
    clip = capacity_clip(rating, x_limits[0], y_limits[0],
                         min(envelope.Env_Elev.max(), y_limits[1]))
    lines = []
    for level, curve in curves.items():
        value = float(level) / (1000 if inflow else 1)
        visible = curve.index.to_series().between(*(1000 * x for x in x_limits))
        if curve[visible].between(*y_limits, inclusive="neither").sum() < 2:
            continue
        label = f"{value:.8g}"
        line, = ax.plot(curve.index / 1000, curve, color=CURVE, lw=1.35, label=label)
        line.set_clip_path(clip, ax.transData)
        line.set_clip_box(ax.bbox)
        lines.append(line)

    limits = []
    line, = ax.plot(rating.MaxRel / 1000, rating.Elev, color=CAPACITY, lw=2,
                    label="Spillway only" if spillway_only else "Maximum discharge")
    limits.append(line)
    line, = ax.plot(envelope.Release / 1000, envelope.Env_Elev, color=ENVELOPE,
                    lw=1.55, label=f"Surcharge envelope · {envelope.Env_Elev.max():g} ft")
    limits.append(line)
    for name, curve in overlays.items():
        if name == "None" or (spillway_only and name.casefold() == "spillway only"):
            continue
        line, = ax.plot(curve.Release / 1000, curve.Elev, "--", lw=1.1,
                        color="#657582", label=name.capitalize())
        limits.append(line)

    ax.set(xlim=x_limits, ylim=y_limits)
    x_step, y_step = config["X_Step"] / 1000, config["Y_Step"]
    if code == "COT":
        x_step, y_step = (2, 1) if detail else (5, 2)
    ax.xaxis.set_major_locator(MultipleLocator(x_step))
    ax.xaxis.set_minor_locator(MultipleLocator(x_step / (5 if code == "COT" and not detail else 2)))
    ax.yaxis.set_major_locator(MultipleLocator(y_step))
    ax.yaxis.set_minor_locator(MultipleLocator(y_step / 2))
    ax.grid(which="major", color="#c6d3da", lw=0.65)
    ax.grid(which="minor", color="#e8edf0", lw=0.4)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=8.5, colors=INK, width=0.7)
    for spine in ax.spines.values():
        spine.set(color="#8799a4", linewidth=0.7)
    ax.set_xlabel("Reservoir release (1,000 cfs)", color=INK, fontsize=9.5)
    ax.set_ylabel("Pool elevation (ft, project datum)", color=INK, fontsize=9.5)
    return lines, limits


def spaced_subset(anchors, offsets, clearances):
    """Choose the straight guide that fits the most ordered, readable labels."""
    count = anchors.shape[1]
    offsets = np.asarray(offsets).T
    clearances = np.asarray(clearances).T
    weights = count * 4 + np.minimum(clearances, 4)
    weights = np.where((offsets <= 2) & (clearances >= 0.35), weights, -np.inf)
    scores = weights.copy()
    previous = np.full(scores.shape, -1, dtype=int)
    for end in range(1, count):
        separated = anchors[:, end, 0, None] - anchors[:, :end, 0] >= 16
        predecessors = np.where(separated, scores[:, :end], -np.inf)
        best = predecessors.argmax(axis=1)
        best_score = predecessors[np.arange(len(best)), best]
        valid = np.isfinite(best_score)
        scores[valid, end] += best_score[valid]
        previous[valid, end] = best[valid]
    guide, index = np.unravel_index(scores.argmax(), scores.shape)
    if not np.isfinite(scores[guide, index]):
        raise ValueError("No readable curve labels in this view")
    kept = []
    while index >= 0:
        kept.append(index)
        index = previous[guide, index]
    return guide, kept[::-1]


def label_panel(ax, lines, limits):
    """Choose label anchors by comparing clear space in display coordinates."""
    if not lines:
        raise ValueError("No visible contours in this view")
    left, right = ax.get_xlim()
    x = np.linspace(left, right, 460)

    def sample(line):
        y = np.interp(x, line.get_xdata(), line.get_ydata(), left=np.nan, right=np.nan)
        clip = line.get_clip_path().get_fully_transformed_path()
        inside = clip.contains_points(ax.transData.transform(np.column_stack((x, y))))
        return np.where(inside, y, np.nan)

    paths = [ax.transData.transform(np.column_stack((x, sample(line)))) for line in lines]
    # The capacity and envelope may have repeated x values. Sample their actual
    # segments in drawing order so the clearance check sees vertical sections.
    for line in limits:
        xy = line.get_xydata()
        t = np.linspace(0, 1, 90, endpoint=True)
        segments = xy[:-1, None] + t[:, None] * np.diff(xy, axis=0)[:, None]
        paths.append(ax.transData.transform(segments.reshape(-1, 2)))

    options, active = [], []
    for index, path in enumerate(paths[:len(lines)]):
        points = path[
            (path[:, 0] > ax.bbox.x0 + 17) & (path[:, 0] < ax.bbox.x1 - 17)
            & (path[:, 1] > ax.bbox.y0 + 10) & (path[:, 1] < ax.bbox.y1 - 10)
        ][::3]
        if not len(points):
            lines[index].set_visible(False)
            continue
        active.append(lines[index])
        others = np.concatenate(paths[:index] + paths[index + 1:])
        others = others[np.isfinite(others).all(axis=1)]
        scale = np.array([12, 7])
        clearance, _ = cKDTree(others / scale).query(points / scale)
        options.append((points, clearance))

    # Find a common straight guide in panel coordinates. Score it against the
    # tightest curve clearance and reject guides that bunch consecutive labels.
    if not active:
        raise ValueError("No visible label anchors in this view")
    slopes, intercepts = np.meshgrid(
        np.linspace(-1.2, 1.2, 97), np.linspace(0.13, 0.87, 75)
    )
    slopes, intercepts = slopes.ravel(), intercepts.ravel()
    anchors, clearances, offsets = [], [], []
    for points, clearance in options:
        x = (points[:, 0] - ax.bbox.x0) / ax.bbox.width - 0.5
        y = (points[:, 1] - ax.bbox.y0) / ax.bbox.height
        error = np.abs(y - (intercepts[:, None] + slopes[:, None] * x))
        nearest = error.argmin(axis=1)
        anchors.append(points[nearest])
        clearances.append(clearance[nearest])
        offsets.append(error[np.arange(len(nearest)), nearest] * ax.bbox.height)

    anchors = np.stack(anchors, axis=1)
    separation = np.diff(anchors, axis=1)
    spaced = (separation[:, :, 0] >= 16).all(axis=1)
    aligned = np.max(offsets, axis=0) <= 2.5
    score = np.min(clearances, axis=0) + 0.25 * np.mean(clearances, axis=0)
    score = np.where(spaced & aligned, score, -np.inf)
    if np.isfinite(score).any():
        guide, kept = score.argmax(), list(range(len(active)))
    else:
        guide, kept = spaced_subset(anchors, offsets, clearances)
    for index in kept:
        point = anchors[guide, index]
        ax.annotate(active[index].get_label(), ax.transData.inverted().transform(point),
                    ha="center", va="center", color=INK, fontsize=9, fontweight="bold",
                    zorder=7, path_effects=[effects.withStroke(linewidth=3, foreground="white")])

    for index, line in enumerate(active):
        line.set_visible(index in kept)
    return [active[index] for index in kept]


def add_example(ax, lines, inflow, code):
    left, right = ax.get_xlim()
    bottom, top = ax.get_ylim()
    candidates = []
    for line in lines:
        level = line.get_label()
        x, y = line.get_xydata().T
        for elevation in ([800] if code == "COT" else range(int(bottom) + 1, int(top))):
            if code == "COT" and level != ("12" if inflow else "0.4"):
                continue
            crosses = np.flatnonzero((y[:-1] < elevation) & (y[1:] >= elevation))
            if len(crosses) != 1:
                continue
            i = crosses.item()
            release = np.interp(elevation, y[i:i + 2], x[i:i + 2])
            if left < release < right:
                distance = abs((release - left) / (right - left) - 0.55)
                distance += abs((elevation - bottom) / (top - bottom) - 0.66)
                candidates.append((distance, elevation, level, release))
    if not candidates:
        return None
    _, elevation, level, release = min(candidates)
    ax.plot([left, release, release], [elevation, elevation, ax.get_ylim()[0]],
            color=EXAMPLE, lw=1.25, linestyle=(0, (4, 3)), zorder=3)
    ax.scatter([release], [elevation], s=23, color=EXAMPLE, edgecolor="white",
               linewidth=0.6, zorder=6)
    measurement = f"{float(level) * 1000:,.0f} cfs inflow" if inflow else f"{level} ft/hr pool rise"
    return f"{elevation:g} ft with {measurement} → {round(release * 10) * 100:,} cfs release"


def add_title_block(fig, full, inflow, code, title, *, landscape):
    """Set the source title-block text beside the interpretation notes."""
    source = full["dfTitleBlock"]
    lines = [" ".join(str(value).split()) for value in source.Text]
    lines = [line for line in lines
             if line and "Reservoir" not in line and line != "JER"
             and not line.startswith("December 2023")]
    lines = ["Emergency Spillway Release Diagram" if line.casefold() == "special curve" else line
             for line in lines]
    if not lines:
        lines.append("Emergency Spillway Release Diagram")
        envelope = full["dfSurchargeCurve"].Env_Elev.max()
        dam_crest = {"DET": 1579, "HCR": 1548}.get(code)
        lines.extend([f"Surcharge envelope – {envelope:g} ft", "All elevations in project datum"])
        if dam_crest:
            lines.extend([f"Top of dam – {dam_crest:g} ft", "U.S. Army Corps of Engineers",
                          "Portland District"])
        else:
            lines.append("Legacy title block unavailable")
    recession_hours = full["recession_hours"] if "recession_hours" in full else full["Ts"] * 24
    lines.append(f"Time of recession: {recession_hours:g} hr")
    lines.append("December 2026 CENWP-ECH-E")

    # Draft_Curve.pdf repeats the inflow wording on several rate-of-rise pages.
    # Carry over the verified periods only for the corresponding measurement.
    draft_hours = {"BLU": 3, "CGR": 3, "COT": 3, "DET": 3, "DOR": 3,
                   "FAL": 3, "FOS": 2, "FRN": 3, "GPR": 3, "HCR": 3, "LOP": 2}
    verified_rise = {"FAL", "FOS", "GPR", "LOP"}
    if code in draft_hours:
        if inflow or code in verified_rise:
            measurement = "inflow" if inflow else "pool elevation rate of change"
            basis = f"Use the preceding {draft_hours[code]}-hour average {measurement} and current pool elevation."
        else:
            basis = "Use current pool elevation and average pool rise. Averaging period pending confirmation."
        notes = [
            "1. Follow the regular flood release schedule until the chart indicates a larger release.",
            f"2. {basis}",
            "3. At maximum pool elevation, release inflow until downstream stages fall below bankfull. Then keep releases at or below bankfull until the flood pool is evacuated.",
        ]
    else:
        notes = [
            "Method: EM 1110-2-3600 (2017), section 4.5.4.",
            "Maximum-discharge curves show design capacity. Project limits may apply to gate openings and concurrent outlet use.",
            "Averaging period pending confirmation.",
        ]
    left = 0.075 if landscape else 0.125
    width = 0.27 if landscape else 0.32
    bottom, top = 0.027, 0.182
    fig.add_artist(Rectangle((left, bottom), 0.95 - left, top - bottom,
                             transform=fig.transFigure, facecolor="white",
                             edgecolor=INK, linewidth=1.15))
    center = left + width / 2
    fig.text(center, top - 0.014, title, color=INK, fontsize=9.3,
             weight="bold", ha="center", va="top")
    fig.text(center, top - 0.036, "\n".join(lines), color=INK, fontsize=8,
             ha="center", va="top", linespacing=1.16)

    notes_left = left + width + 0.035
    fig.text(notes_left, top - 0.014, "Notes", color=INK,
             fontsize=9, weight="bold", va="top")
    body = "\n".join(fill(note, width=88 if landscape else 60,
                          subsequent_indent="   " if note[:1].isdigit() else "")
                     for note in notes)
    fig.text(notes_left, top - 0.036, body, color=INK,
             fontsize=8.3, va="top", linespacing=1.22)


def make_inset(fig, main, lines):
    """Place the zoom only where its panel and tick labels clear the plotted data."""
    fig.canvas.draw()
    paths = [line.get_path().transformed(main.transData + main.transAxes.inverted())
             for line in lines]
    sizes = ((0.49, 0.42), (0.46, 0.39), (0.43, 0.35))
    placements = [(width, height, x, y)
                  for width, height in sizes
                  for x in (0.97 - width, 0.91 - width, 0.08)
                  for y in (0.11, 0.18, 0.55)]
    placements.extend((width, height, x, y)
                      for width, height in (*sizes, (0.43, 0.32), (0.40, 0.31))
                      for x in (0.97 - width, 0.91 - width, 0.08)
                      for y in (0.075, 0.11, 0.18, 0.55))
    for width, height, x, y in placements:
        padded = Bbox.from_extents(x - 0.043, y - 0.057,
                                   x + width + 0.006, y + height + 0.045)
        if not any(path.intersects_bbox(padded, filled=False) for path in paths):
            return main.inset_axes([x, y, width, height]), True

    # Keep the zoom legible beside the main panel when an inset would cover data.
    main.set_position([0.075, 0.237, 0.51, 0.718])
    return fig.add_axes([0.635, 0.40, 0.315, 0.39]), False


def add_contour_callout(ax, curves, bounds, caption, inset=None, target_line=None):
    """Find open space for a short arrow to a visible contour."""
    fig = ax.figure
    renderer = fig.canvas.get_renderer()
    font = FontProperties(size=8.5 if target_line is not None else 9, weight="bold")
    width, height, _ = renderer.get_text_width_height_descent(caption, font, False)
    paths = [line.get_path().transformed(ax.transData) for line in (*curves, *bounds)]
    target_paths = [paths[len(curves) + bounds.index(target_line)]] if target_line is not None else paths[:len(curves)]
    samples = [path.interpolated(8).vertices for path in target_paths]
    if target_line is None:
        samples = [points[line.get_clip_path().get_fully_transformed_path().contains_points(points)]
                   for line, points in zip(curves, samples)]
    targets = np.concatenate(samples)
    owners = np.repeat(np.arange(len(samples)), [len(points) for points in samples])
    blocked = [label.get_window_extent(renderer).expanded(1.15, 1.3) for label in ax.texts]
    if inset is not None:
        blocked.append(inset.get_tightbbox(renderer).expanded(1.04, 1.10))

    interior = ax.bbox.padded(-9)
    usable = [i for i, p in enumerate(targets) if interior.contains(*p)
              and not any(box.padded(7).contains(*p) for box in blocked)]
    if not usable:
        return False
    targets, owners = targets[usable], owners[usable]
    # Keep arrow tips off segments shared with a capacity or surcharge line.
    edge_samples = []
    for line, path in zip(bounds, paths[len(curves):]):
        segments = []
        if line is target_line:
            edge_samples.append(np.empty((0, 2)))
            continue
        for start, end in zip(path.vertices[:-1], path.vertices[1:]):
            if np.isfinite([start, end]).all():
                steps = max(2, int(np.ceil(np.linalg.norm(end - start) / 2)) + 1)
                segments.append(np.linspace(start, end, steps))
        edge_samples.append(np.concatenate(segments) if segments else np.empty((0, 2)))
    boundary = cKDTree(np.concatenate(edge_samples))
    envelope = cKDTree(edge_samples[1])
    separation, _ = boundary.query(targets)
    distinct = separation >= (12 if target_line is not None else 18)
    if not distinct.any():
        return False
    targets, owners = targets[distinct], owners[distinct]
    tree = cKDTree(targets)
    options = []
    for x in np.linspace(interior.x0 + width / 2 + 5, interior.x1 - width / 2 - 5, 17):
        for y in np.linspace(interior.y0 + height / 2 + 5, interior.y1 - height / 2 - 5, 15):
            box = Bbox.from_bounds(x - width / 2 - 5, y - height / 2 - 5, width + 10, height + 10)
            if any(box.overlaps(other) for other in blocked):
                continue
            if any(path.intersects_bbox(box, filled=False) for path in paths):
                continue
            distance, index = tree.query((x, y))
            target = targets[index]
            if any(other.padded(3).contains(*point) for other in blocked
                   for point in np.linspace((x, y), target, 7)):
                continue
            arrow_points = np.linspace((x, y), target, max(2, int(distance)))
            near_envelope = envelope.query(arrow_points)[0].min() < 4
            near_boundary = boundary.query(arrow_points)[0].min() < 4
            arrow = PlotPath([(x, y), target])
            crossings = sum(other.intersects_path(arrow, filled=False)
                            for owner, other in enumerate(paths[:len(curves)])
                            if target_line is not None or owner != owners[index])
            options.append((near_envelope, near_boundary, crossings, abs(distance - 58), x, y, index))
    if not options:
        return False
    _, _, _, _, x, y, index = min(options)
    inverse = ax.transData.inverted()
    color = CURVE if target_line is None else target_line.get_color()
    ax.annotate(
        caption, xy=inverse.transform(targets[index]), xytext=inverse.transform((x, y)),
        ha="center", va="center", color=color, fontproperties=font, zorder=8,
        bbox={"boxstyle": "round,pad=0.24", "facecolor": "white", "edgecolor": color},
        arrowprops={"arrowstyle": "->", "color": color, "linewidth": 1.15, "shrinkB": 0},
    )
    return True


def save_sheet(fig, destination, extension):
    """Publish a complete image without opening the destination for writing."""
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w+b", dir=destination.parent,
                                         prefix=".esrd-", suffix=".tmp", delete=False) as stream:
            temporary_path = Path(stream.name)
            fig.savefig(stream, format=extension, dpi=240)
        # Close the handle before replacing an existing image on Windows.
        temporary_path.replace(destination)
    except OSError as error:
        raise OSError(f"Could not save ESRD sheet to {destination}: {error}") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def write_sheet(full, detail, inflow, output, code="COT", title="Cottage Grove Reservoir",
                formats=("pdf", "png"), inset=False):
    if inset:
        fig, main = plt.subplots(figsize=(13, 9))
        fig.subplots_adjust(left=0.075, right=0.95, top=0.955, bottom=0.237)
    else:
        fig, (main, zoom) = plt.subplots(2, 1, figsize=(8.5, 11))
        fig.subplots_adjust(left=0.125, right=0.95, top=0.955, bottom=0.237, hspace=0.36)
    full_lines, bounds = plot_panel(main, full, inflow, detail=False, code=code)
    embedded = False
    if inset:
        zoom, embedded = make_inset(fig, main, [*full_lines, *bounds])
    zoom_lines, zoom_bounds = plot_panel(zoom, detail, inflow, detail=True, code=code)
    if inset:
        zoom.set(xlabel=None, ylabel=None, facecolor="white")
        for spine in zoom.spines.values():
            spine.set(color="#657582", linewidth=0.9)
        zoom.add_artist(Rectangle((-0.022, -0.07), 1.044, 0.07,
                                  transform=zoom.transAxes, facecolor="white",
                                  edgecolor="none", clip_on=False, zorder=-1))
        for tick in (*zoom.get_xticklabels(), *zoom.get_yticklabels()):
            tick.set_bbox({"facecolor": "white", "edgecolor": "none", "pad": 0.6})
    fig.canvas.draw()
    shown_main = label_panel(main, full_lines, bounds)
    shown_zoom = label_panel(zoom, zoom_lines, zoom_bounds)
    inset_to_avoid = zoom if embedded else None
    for line in bounds:
        if line.get_label().casefold() == "spillway only":
            add_contour_callout(main, shown_main, bounds, "Spillway only",
                                inset=inset_to_avoid, target_line=line)
    if bounds[0].get_label() == "Maximum discharge":
        add_contour_callout(main, shown_main, bounds, "Spillway and Regulating Outlets",
                            inset=inset_to_avoid, target_line=bounds[0])
    callout = "Inflow (kcfs)" if inflow else "Rate of rise (ft/hr)"
    if not add_contour_callout(main, shown_main, bounds, callout, inset=zoom if embedded else None):
        add_contour_callout(zoom, shown_zoom, zoom_bounds, callout)
    # Uncomment to restore the worked example and its guide lines.
    # example = add_example(zoom, shown_zoom, inflow, code)
    # if example:
    #     fig.text(main.get_position().x0, 0.222, f"Worked example   {example}",
    #              fontsize=9.5, color=EXAMPLE, weight="bold")

    add_title_block(fig, full, inflow, code, title, landscape=inset)
    name = f"{code}_{'inflow' if inflow else 'rate_of_rise'}_{'inset' if inset else 'reference'}"
    for extension in formats:
        save_sheet(fig, output / f"{name}.{extension}", extension)
    plt.close(fig)
    return len(shown_main), len(full_lines), len(shown_zoom), len(zoom_lines), embedded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("out") / "reference")
    output = parser.parse_args().output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    hours = read_recession_hours()
    with tempfile.TemporaryDirectory(prefix="esrd-reference-") as directory:
        work = Path(directory)
        for subdirectory in ("config", "scripts", "out"):
            (work / subdirectory).mkdir()
        full = run_legacy(SOURCE / "config" / "COT_CONFIG.csv", work, hours)
        detail = run_legacy(SOURCE / "config" / "COT_Small_CONFIG.csv", work, hours)
        write_sheet(full, detail, True, output)
        write_sheet(full, detail, False, output)


if __name__ == "__main__":
    main()
