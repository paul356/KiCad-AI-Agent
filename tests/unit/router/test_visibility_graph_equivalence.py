"""Bulk visibility construction must be bit-identical to the brute-force loop.

The reference implementation below is the original (pre-vectorisation)
double loop: every node pair is tested against every obstacle on the layer
with ``seg.intersects(shape) and not seg.touches(shape)``.  It also keeps the
original node construction and via-legal logic, so the whole graph — node ids,
node order, adjacency sets and via edges — is compared, not just the edge set.
"""

from __future__ import annotations

import math
import time

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, Polygon, box

from kcaa.router.visibility_graph import (
    DEFAULT_VIA_COST_FN,
    RouteNode,
    VisibilityGraph,
    build_visibility_graph,
)
from kcaa.router.world_model import Obstacle

# ---------------------------------------------------------------------------
# Reference: the original brute-force builder
# ---------------------------------------------------------------------------


def _ref_is_free(pt: tuple[float, float], obstacles: list[Obstacle]) -> bool:
    """Original per-point via-legality test (boundary contact is free)."""
    probe = Point(pt[0], pt[1])
    for o in obstacles:
        if o.net is not None:
            continue
        if o.shape.intersects(probe) and not o.shape.touches(probe):
            if o.shape.contains(probe):
                return False
            if not o.shape.touches(probe):
                return False
    return True


def reference_build_visibility_graph(
    obstacles: list[Obstacle],
    layers: list[str],
    start: tuple[float, float],
    end: tuple[float, float],
    via_pairs: list[tuple[str, str]] | None = None,
    start_layer: str | None = None,
    end_layer: str | None = None,
    board_limit: Polygon | None = None,
) -> VisibilityGraph:
    via_pairs = list(via_pairs or [])
    if not layers:
        raise ValueError("layers must be a non-empty list")

    graph = VisibilityGraph(via_cost_fn=DEFAULT_VIA_COST_FN)
    counter = 0
    per_layer_obs: dict[str, list[Obstacle]] = {
        layer: [o for o in obstacles if layer in o.layers] for layer in layers
    }
    per_layer_pts: dict[str, list[tuple[float, float]]] = {layer: [] for layer in layers}

    def new_node(x: float, y: float, layer: str) -> RouteNode:
        nonlocal counter
        node = RouteNode(x=x, y=y, layer=layer, node_id=counter)
        graph.add_node(node)
        counter += 1
        per_layer_pts[layer].append((x, y))
        return node

    per_layer_nodes: dict[str, list[RouteNode]] = {}
    if start_layer is not None:
        per_layer_nodes[start_layer] = [new_node(start[0], start[1], start_layer)]
    if end_layer is not None:
        per_layer_nodes.setdefault(end_layer, []).append(new_node(end[0], end[1], end_layer))
    for layer in layers:
        per_layer_nodes.setdefault(layer, [])
    for layer in layers:
        nodes = per_layer_nodes[layer]
        if layer != start_layer and not any(n.x == start[0] and n.y == start[1] for n in nodes):
            nodes.append(new_node(start[0], start[1], layer))
        if layer != end_layer and not any(n.x == end[0] and n.y == end[1] for n in nodes):
            nodes.append(new_node(end[0], end[1], layer))
        for o in per_layer_obs[layer]:
            if o.net is not None:
                continue
            for x, y in o.shape.exterior.coords:
                nodes.append(new_node(x, y, layer))

    # Brute-force edge loop: every pair against every same-layer obstacle.
    for layer in layers:
        nodes = per_layer_nodes[layer]
        layer_obs = per_layer_obs[layer]
        bounds = [o.shape.bounds for o in layer_obs]
        # Preparing is performance-only; the predicate is unchanged.
        for o in layer_obs:
            shapely.prepare(o.shape)
        n = len(nodes)
        for i in range(n):
            a = nodes[i]
            for j in range(i + 1, n):
                b = nodes[j]
                minx = min(a.x, b.x)
                maxx = max(a.x, b.x)
                miny = min(a.y, b.y)
                maxy = max(a.y, b.y)
                near = [
                    o
                    for (bx0, by0, bx1, by1), o in zip(bounds, layer_obs)
                    if not (bx1 < minx or bx0 > maxx or by1 < miny or by0 > maxy)
                ]
                seg = LineString([(a.x, a.y), (b.x, b.y)])
                visible = True
                for o in near:
                    # The definition of blocking, verbatim.
                    if shapely.intersects(o.shape, seg) and not shapely.touches(o.shape, seg):
                        visible = False
                        break
                if not visible:
                    continue
                if board_limit is not None and not board_limit.covers(seg):
                    continue
                graph.add_edge(a.node_id, b.node_id)

    all_pts: set[tuple[float, float]] = set()
    for pts in per_layer_pts.values():
        all_pts.update(pts)
    via_legal: set[tuple[float, float]] = set()
    for pt in all_pts:
        if board_limit is not None and not board_limit.covers(Point(pt[0], pt[1])):
            continue
        if all(_ref_is_free(pt, layer_obs) for layer_obs in per_layer_obs.values()):
            via_legal.add(pt)

    def find_node(layer: str, pt: tuple[float, float]) -> RouteNode | None:
        for node in per_layer_nodes[layer]:
            if node.x == pt[0] and node.y == pt[1]:
                return node
        return None

    for pt in via_legal:
        for layer in layers:
            if find_node(layer, pt) is None:
                per_layer_nodes[layer].append(new_node(pt[0], pt[1], layer))
    for pt in via_legal:
        nodes_by_layer = {layer: find_node(layer, pt) for layer in layers}
        for top, bot in via_pairs:
            a = nodes_by_layer.get(top)
            b = nodes_by_layer.get(bot)
            if a is not None and b is not None:
                graph.add_via_edge(a.node_id, b.node_id)
    return graph


def _graph_signature(graph: VisibilityGraph):
    nodes = [(n.node_id, n.x, n.y, n.layer) for n in graph.nodes]
    adjacency = {nid: set(nb) for nid, nb in graph.adj.items()}
    return nodes, adjacency, set(graph.via_edges)


# ---------------------------------------------------------------------------
# Random scene generation
# ---------------------------------------------------------------------------


def _random_obstacle(rng: np.random.Generator, layers: list[str], net: str | None) -> Obstacle:
    kind = rng.choice(["rect", "circle", "poly", "tri"])
    cx = float(rng.uniform(0.0, 60.0))
    cy = float(rng.uniform(0.0, 60.0))
    if kind == "rect":
        w = float(rng.uniform(0.5, 6.0))
        h = float(rng.uniform(0.5, 6.0))
        shape = box(cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
    elif kind == "circle":
        shape = Point(cx, cy).buffer(float(rng.uniform(0.3, 3.0)), quad_segs=1)
    elif kind == "poly":
        count = int(rng.integers(3, 7))
        angles = np.sort(rng.uniform(0.0, 2.0 * math.pi, count))
        radii = rng.uniform(0.5, 4.0, count)
        shape = Polygon(
            [
                (cx + radii[k] * math.cos(angles[k]), cy + radii[k] * math.sin(angles[k]))
                for k in range(count)
            ]
        )
        if not shape.is_valid:
            shape = shape.buffer(0)
        if shape.geom_type != "Polygon":
            shape = box(cx - 1.0, cy - 1.0, cx + 1.0, cy + 1.0)
    else:
        shape = Polygon(
            [
                (cx, cy),
                (cx + float(rng.uniform(1.0, 4.0)), cy),
                (cx, cy + float(rng.uniform(1.0, 4.0))),
            ]
        )
    layer_set = [str(rng.choice(layers))] if rng.random() < 0.8 else list(layers)
    return Obstacle(shape=shape, layers=frozenset(layer_set), net=net, kind="pad")


def _assert_identical(a: VisibilityGraph, b: VisibilityGraph) -> None:
    nodes_a, adj_a, via_a = _graph_signature(a)
    nodes_b, adj_b, via_b = _graph_signature(b)
    assert nodes_a == nodes_b
    assert adj_a == adj_b
    assert via_a == via_b


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_bulk_matches_brute_force_on_random_scenes():
    """~200 seeded random small scenes: identical graphs."""
    rng = np.random.default_rng(20241205)
    for scene in range(200):
        if scene < 160:
            obstacle_count = int(rng.integers(5, 16))
        else:
            obstacle_count = int(rng.integers(16, 61))
        layers = ["F", "B"] if rng.random() < 0.5 else ["F"]
        obstacles = [
            _random_obstacle(
                rng,
                layers,
                None if rng.random() < 0.75 else "VCC",
            )
            for _ in range(obstacle_count)
        ]
        start = (float(rng.uniform(0.0, 60.0)), float(rng.uniform(0.0, 60.0)))
        end = (float(rng.uniform(0.0, 60.0)), float(rng.uniform(0.0, 60.0)))
        via_pairs = [("F", "B")] if len(layers) > 1 and rng.random() < 0.5 else None
        if rng.random() < 0.5:
            start_layer, end_layer = None, None
        else:
            start_layer, end_layer = layers[0], layers[-1]
        board = None
        if rng.random() < 0.3:
            board = box(-5.0, -5.0, 65.0, 65.0) if rng.random() < 0.5 else box(8.0, 8.0, 52.0, 52.0)
        kwargs = {
            "via_pairs": via_pairs,
            "start_layer": start_layer,
            "end_layer": end_layer,
            "board_limit": board,
        }

        actual = build_visibility_graph(obstacles, layers, start, end, **kwargs)
        expected = reference_build_visibility_graph(obstacles, layers, start, end, **kwargs)
        _assert_identical(actual, expected)


def _capsule(rng: np.random.Generator, board: float = 40.0) -> Obstacle:
    cx = float(rng.uniform(0.0, board))
    cy = float(rng.uniform(0.0, board))
    angle = float(rng.uniform(0.0, math.pi))
    length = float(rng.uniform(1.0, 6.0))
    half = length / 2.0
    line = LineString(
        [
            (cx - half * math.cos(angle), cy - half * math.sin(angle)),
            (cx + half * math.cos(angle), cy + half * math.sin(angle)),
        ]
    )
    return Obstacle(
        shape=line.buffer(float(rng.uniform(0.15, 0.6)), quad_segs=2),
        layers=frozenset({"F"}),
        net=None,
        kind="track",
    )


@pytest.mark.slow
@pytest.mark.performance
def test_build_is_fast_on_thousands_of_vertices():
    """250 capsule obstacles (~3k hull vertices) build in well under 10 s.

    The brute-force loop performs ~5 million Python-level shapely calls on this
    scene (minutes); the bulk construction must stay in seconds.
    """
    rng = np.random.default_rng(7)
    obstacles = [_capsule(rng) for _ in range(250)]
    vertex_total = sum(len(o.shape.exterior.coords) for o in obstacles)
    assert vertex_total > 2000  # a few thousand vertices, as the issue reports

    started = time.perf_counter()
    graph = build_visibility_graph(obstacles, ["F"], (0.0, 0.0), (40.0, 40.0))
    elapsed = time.perf_counter() - started

    assert len(graph.nodes) >= vertex_total
    assert graph.adj[0] and graph.adj[1]
    assert elapsed < 10.0, f"visibility build took {elapsed:.2f}s"
