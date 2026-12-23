"""Turn a CSG tree into SolidCraft features.

Two steps. `Planner` reduces the tree to booleans over leaves, each leaf one shape
SolidCraft can build; `Builder` creates them in a session. A shape with no exact
equivalent becomes a mesh leaf: OpenSCAD renders it and SolidCraft turns the triangles
into a flat-faced solid.
"""

from __future__ import annotations

import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import csg, geom
from .csg import Node
from .geom import IDENTITY3, IDENTITY4, Matrix, Vec
from .tools import OpenScad, SolidCraft, ToolError

GROUPS = {"group", "union", "color", "render"}
SHAPES_3D = {"cube", "sphere", "cylinder", "polyhedron", "linear_extrude", "rotate_extrude", "surface", "roof"}
SHAPES_2D = {"square", "circle", "polygon", "text", "projection", "offset", "fill"}
REFERENCE_SIDES = 180


@dataclass
class Leaf:
    """One solid. `source` redraws it in OpenSCAD if SolidCraft cannot build it."""

    kind: str
    source: Node
    params: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    turned_by: Node | None = None  # the rotate_extrude a revolve came from


@dataclass
class Op:
    kind: str  # union, difference, intersection
    parts: list["Leaf | Op"]


@dataclass
class Shape2D:
    source: Node
    circle: tuple[Vec, float] | None = None
    loops: list[list[Vec]] = field(default_factory=list)


def combine(kind: str, parts: list[Any]) -> Any:
    """A boolean of parts, where None is nothing at all; simplified where possible."""
    if kind == "union":
        flat = []
        for part in parts:
            if isinstance(part, Op) and part.kind == "union":
                flat += part.parts
            elif part is not None:
                flat.append(part)
        parts = flat
    elif not parts or parts[0] is None or (kind == "intersection" and None in parts):
        return None
    elif kind == "difference":
        cut = combine("union", parts[1:])
        parts = [parts[0]] + (cut.parts if isinstance(cut, Op) and cut.kind == "union" else [cut] if cut else [])
    return None if not parts else parts[0] if len(parts) == 1 else Op(kind, parts)


def map_leaves(tree: Any, change) -> Any:
    if tree is None:
        return None
    if isinstance(tree, Op):
        return combine(tree.kind, [map_leaves(p, change) for p in tree.parts])
    return change(tree)


def leaves(tree: Any) -> list[Any]:
    if tree is None:
        return []
    return [l for p in tree.parts for l in leaves(p)] if isinstance(tree, Op) else [tree]


def dimension(node: Node) -> int | None:
    """2 or 3, or None for a node with nothing in it."""
    if node.name in SHAPES_3D:
        return 3
    if node.name in SHAPES_2D:
        return 2
    if node.name == "import":
        return 2 if str(node.args.get("file", "")).lower().endswith((".svg", ".dxf")) else 3
    for child in node.children:
        found = None if "%" in child.modifier else dimension(child)
        if found:
            return found
    return None


def placed(node: Node, m: Matrix) -> Node:
    return node if m == IDENTITY4 else Node("multmatrix", {"0": [list(row) for row in m]}, [node])


def lift(t: Matrix) -> Matrix:
    """A 2D (3x3) matrix as a 3D one."""
    return ((t[0][0], t[0][1], 0, t[0][2]), (t[1][0], t[1][1], 0, t[1][2]), (0, 0, 1, 0), (0, 0, 0, 1))


def matrix_of(node: Node) -> Matrix:
    return tuple(tuple(float(x) for x in row) for row in node.args["0"])


class Planner:
    def __init__(self, scad: OpenScad, work: Path, smooth_from: int = 16):
        self.scad = scad
        self.work = work
        self.smooth_from = smooth_from
        self.warnings: list[str] = []
        self.count = 0

    def plan(self, root: Node) -> Leaf | Op | None:
        kept = []
        for child in root.children:
            if "%" not in child.modifier and dimension(child) == 2:
                self.warnings.append(f"skipped a flat (2D) shape at the top level: {child.name}")
            else:
                kept.append(child)
        root.children = kept
        return self.solid(root, IDENTITY4)

    def is_smooth(self, node: Node) -> bool:
        """Few sides are a design choice (a hexagon); many sides stand for a circle."""
        fn = node.args.get("$fn") or 0
        return fn <= 0 or fn >= self.smooth_from

    def sides(self, node: Node, radius: float) -> int:
        a = node.args
        return geom.fragments(radius, a.get("$fn") or 0, a.get("$fa") or 12, a.get("$fs") or 2)

    # Solids

    def solid(self, node: Node, m: Matrix) -> Leaf | Op | None:
        if "%" in node.modifier:
            return None
        if node.name in GROUPS:
            return combine("union", [self.solid(c, m) for c in node.children])
        if node.name in ("difference", "intersection"):
            children = [c for c in node.children if "%" not in c.modifier]
            return combine(node.name, [self.solid(c, m) for c in children])
        if node.name == "multmatrix":
            inner = geom.matmul(m, matrix_of(node))
            return combine("union", [self.solid(c, inner) for c in node.children])
        build = getattr(self, f"_{node.name}", None)
        if build is None:
            if dimension(node) is None:
                return None
            return self.mesh(node, m, f"{node.name}() has no exact equivalent")
        return build(node, m)

    def mesh(self, node: Node, m: Matrix, reason: str) -> Leaf:
        return Leaf("mesh", placed(node, m), reason=reason)

    def _cube(self, node: Node, m: Matrix):
        size = node.args["size"]
        if min(size) <= 0:
            return None
        x, y, z = size
        centre = node.args.get("center")
        lo = (-x / 2, -y / 2, -z / 2) if centre else (0.0, 0.0, 0.0)
        axes = [geom.column(m, i) for i in range(3)]
        if all(sum(abs(c) > 1e-12 for c in axis) == 1 for axis in axes):
            corners = [geom.apply(m, lo), geom.apply(m, tuple(a + b for a, b in zip(lo, size)))]
            low = [min(c) for c in zip(*corners)]
            high = [max(c) for c in zip(*corners)]
            return Leaf("box", placed(node, m), {"corner": low, "size": [h - l for l, h in zip(low, high)]})
        f = geom.frame(m)
        if f is None:
            return self.mesh(node, m, "a sheared cube")
        square = [(lo[0], lo[1]), (lo[0] + x, lo[1]), (lo[0] + x, lo[1] + y), (lo[0], lo[1] + y)]
        return self.extrusion(f, [square], lo[2], z, placed(node, m))

    def _cylinder(self, node: Node, m: Matrix):
        h, r1, r2 = node.args["h"], node.args["r1"], node.args["r2"]
        if h <= 0 or max(r1, r2) <= 0 or min(r1, r2) < 0:
            return None
        z = -h / 2 if node.args.get("center") else 0.0
        f = geom.frame(m)
        if self.is_smooth(node):
            if f is not None and f.circle_scale:
                node.smooth = True
                return self.round(f, (0.0, 0.0), r1, r2, z, h, placed(node, m))
            return self.mesh(node, m, "a cylinder stretched into an oval")
        if f is None or not geom.same(r1, r2):
            return self.mesh(node, m, "a flat-sided cone")
        return self.extrusion(f, [geom.regular_polygon(r1, self.sides(node, r1))], z, h, placed(node, m))

    def _sphere(self, node: Node, m: Matrix):
        r = node.args["r"]
        if r <= 0:
            return None
        f = geom.frame(m)
        k = f.circle_scale if f else None
        if not self.is_smooth(node):
            return self.mesh(node, m, "a sphere with few sides")
        if not k or not geom.same(k, abs(f.z_scale)):
            return self.mesh(node, m, "a sphere stretched into an ellipsoid")
        node.smooth = True
        return Leaf("sphere", placed(node, m), {"center": geom.column(m, 3), "radius": r * k})

    def round(self, f: geom.Frame, centre: Vec, r1: float, r2: float, z: float, h: float, source: Node) -> Leaf:
        k = f.circle_scale
        base, axis = f.world(centre, z), geom.scaled(f.normal, math.copysign(1.0, f.z_scale))
        height = h * abs(f.z_scale)
        if geom.same(r1, r2):
            return Leaf("cylinder", source, {"base": base, "axis": axis, "radius": r1 * k, "height": height})
        if r1 < r2:  # stand a cone on its larger end, so a point is always the top
            base, axis, r1, r2 = f.world(centre, z + h), geom.scaled(axis, -1.0), r2, r1
        return Leaf("cone", source, {"base": base, "axis": axis, "radius": r1 * k, "top": r2 * k, "height": height})

    def extrusion(self, f: geom.Frame, loops: list[list[Vec]], z: float, h: float, source: Node) -> Leaf | None:
        flat = [l for l in (geom.clean_loop([f.point(p) for p in loop]) for loop in loops) if l]
        if not flat:
            return None
        return Leaf("extrude", source, {
            "origin": f.world((0.0, 0.0), z), "x_dir": f.x_dir, "y_dir": f.y_dir,
            "loops": flat, "distance": h * f.z_scale,
        })

    def _linear_extrude(self, node: Node, m: Matrix):
        a = node.args
        height = a.get("height", 100.0)
        direction = a.get("v")
        if direction:
            if abs(direction[0]) > 1e-12 or abs(direction[1]) > 1e-12 or direction[2] <= 0:
                return self.mesh(node, m, "a slanted extrusion")
        if height <= 0 or not node.children:
            return None
        if a.get("twist"):
            return self.mesh(node, m, "a twisted extrusion")
        scale = a.get("scale", 1.0)
        if any(s != 1 for s in (scale if isinstance(scale, list) else [scale])):
            return self.mesh(node, m, "a tapered extrusion")
        f = geom.frame(m)
        if f is None:
            return self.mesh(node, m, "a sheared extrusion")
        z = -height / 2 if a.get("center") else 0.0

        def raise_shape(shape: Shape2D):
            source = placed(Node("linear_extrude", dict(a), [shape.source]), m)
            if shape.circle and f.circle_scale:
                centre, r = shape.circle
                shape.source.children[0].smooth = True
                return self.round(f, centre, r, r, z, height, source)
            return self.extrusion(f, self.outline(shape), z, height, source)

        # Extruding each outline and then cutting gives the same solid as cutting the
        # outlines first, and it keeps every hole a feature of its own.
        flat = combine("union", [self.flat(c, IDENTITY3) for c in node.children])
        return map_leaves(flat, raise_shape)

    def _rotate_extrude(self, node: Node, m: Matrix):
        a = node.args
        angle = a.get("angle", 360.0)
        angle = 360.0 if abs(angle) >= 360 else angle
        if not node.children or angle == 0:
            return None
        f = geom.frame(m)
        k = f.circle_scale if f else None
        if not self.is_smooth(node):
            return self.mesh(node, m, "a turned shape with few sides")
        if not k or not geom.same(k, abs(f.z_scale)):
            return self.mesh(node, m, "a stretched turned shape")
        node.smooth = True
        start = math.radians(a.get("start") or 0.0)
        local_x = geom.unit(tuple(c - o for c, o in zip(f.world((math.cos(start), math.sin(start))), f.origin)))
        axis = geom.scaled(f.normal, math.copysign(1.0, f.z_scale))
        # OpenSCAD turns x towards y; SolidCraft turns the profile towards the sketch normal.
        towards = geom.apply(tuple(row[:3] + (0,) for row in m[:3]), (-math.sin(start), math.cos(start), 0.0))
        sense = math.copysign(1.0, geom.dot(geom.cross(local_x, axis), towards))

        def turn(shape: Shape2D):
            turned = Node("rotate_extrude", dict(a), [shape.source], smooth=True)
            params = {"origin": f.origin, "x_dir": local_x, "y_dir": axis, "angle": angle * sense}
            if shape.circle:
                (cx, cy), r = shape.circle
                shape.source.children[0].smooth = True
                params |= {"center": (cx * k, cy * k), "radius": r * k}
            else:
                scaled = [geom.clean_loop([(x * k, y * k) for x, y in l]) for l in self.outline(shape)]
                params["loops"] = [l for l in scaled if l]
                if not params["loops"]:
                    return None
            return Leaf("revolve", placed(turned, m), params, turned_by=node)

        flat = combine("union", [self.flat(c, IDENTITY3) for c in node.children])
        return map_leaves(flat, turn)

    # Flat shapes

    def flat(self, node: Node, t: Matrix) -> Shape2D | Op | None:
        if "%" in node.modifier:
            return None
        if node.name in GROUPS:
            return combine("union", [self.flat(c, t) for c in node.children])
        if node.name in ("difference", "intersection"):
            children = [c for c in node.children if "%" not in c.modifier]
            return combine(node.name, [self.flat(c, t) for c in children])
        if node.name == "multmatrix":
            r = matrix_of(node)
            inner = geom.matmul(t, ((r[0][0], r[0][1], r[0][3]), (r[1][0], r[1][1], r[1][3]), (0, 0, 1)))
            return combine("union", [self.flat(c, inner) for c in node.children])
        source = Node("multmatrix", {"0": [list(row) for row in lift(t)]}, [node])
        if node.name == "square":
            x, y = node.args["size"]
            if min(x, y) <= 0:
                return None
            ox, oy = (-x / 2, -y / 2) if node.args.get("center") else (0.0, 0.0)
            loops = [[(ox, oy), (ox + x, oy), (ox + x, oy + y), (ox, oy + y)]]
        elif node.name == "circle":
            r = node.args["r"]
            if r <= 0:
                return None
            a, b = (t[0][0], t[1][0]), (t[0][1], t[1][1])
            if self.is_smooth(node) and geom.square_to(a, b) and geom.same(geom.length(a), geom.length(b)):
                return Shape2D(source, circle=((t[0][2], t[1][2]), r * geom.length(a)))
            loops = [geom.regular_polygon(r, self.sides(node, r))]
        elif node.name == "polygon" and len(node.args.get("paths") or []) < 2:
            points = node.args["points"]
            paths = node.args.get("paths") or [range(len(points))]
            loops = [[points[int(i)] for i in paths[0]]]
        elif dimension(node) is None:
            return None
        else:
            # Text, offsets, several paths and so on: OpenSCAD works out the outline.
            self.count += 1
            slab = Node("linear_extrude", {"height": 1.0}, [node])
            mesh = self.scad.mesh(csg.write(slab), self.work / f"outline_{self.count:04}.obj")
            loops = mesh.bottom_loops() if mesh else []
        moved = [[geom.apply(t, tuple(p[:2])) for p in loop] for loop in loops]
        return Shape2D(source, loops=moved) if moved else None

    def outline(self, shape: Shape2D) -> list[list[Vec]]:
        if not shape.circle:
            return shape.loops
        node = shape.source.children[0]  # a circle about to be stretched into an oval
        t = matrix_of(shape.source)
        points = geom.regular_polygon(node.args["r"], self.sides(node, node.args["r"]))
        return [[geom.apply(t, (x, y, 0.0))[:2] for x, y in points]]


class Builder:
    def __init__(self, session: SolidCraft, scad: OpenScad, work: Path):
        self.session = session
        self.scad = scad
        self.work = work
        self.names: Counter[str] = Counter()
        self.features: Counter[str] = Counter()
        self.meshed: list[str] = []

    def name(self, kind: str) -> str:
        self.names[kind] += 1
        return f"{kind}_{self.names[kind]:03}"

    def build(self, tree: Leaf | Op | None) -> list[str]:
        """Build a plan and return the names of the bodies it leaves."""
        self.render([l for l in leaves(tree) if l.kind == "mesh"])
        return self.make(tree) if tree else []

    def render(self, meshes: list[Leaf]) -> None:
        def one(job: tuple[str, Leaf]) -> None:
            name, leaf = job
            leaf.params = {"name": name, "found": self.scad.mesh(csg.write(leaf.source), self.work / f"{name}.obj")}

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(one, [(self.name("mesh"), leaf) for leaf in meshes]))

    def make(self, tree: Leaf | Op) -> list[str]:
        if isinstance(tree, Leaf):
            return self.leaf(tree)
        if tree.kind == "union":
            return self.join([name for part in tree.parts for name in self.make(part)])
        first = self.make(tree.parts[0])
        if tree.kind == "difference":
            tools = [name for part in tree.parts[1:] for name in self.make(part)] if first else []
            return self.combine("cut", self.join(first), tools) if tools else first
        for part in tree.parts[1:]:
            if not first:
                break
            first = self.intersect(self.join(first), self.join(self.make(part)))
        return first

    def join(self, bodies: list[str]) -> list[str]:
        return self.combine("join", bodies[:1], bodies[1:]) if len(bodies) > 1 else bodies

    def intersect(self, target: list[str], tool: list[str]) -> list[str]:
        if not tool:
            self.session.batch([("solid.remove", {"bodies": target})])
            return []
        try:
            return self.combine("intersect", target, tool)
        except ToolError as error:
            if "intersection is empty" not in str(error):
                raise
            self.session.batch([("solid.remove", {"bodies": target + tool})])
            return []

    def combine(self, operation: str, target: list[str], tools: list[str]) -> list[str]:
        params = {"target": target[0], "tools": tools, "operation": operation}
        if operation == "join":
            params["touching"] = "one_body"
        done = self.session.batch([("solid.combine", params)])[-1]
        self.features[operation] += 1
        gone = set(done["removed_bodies"]) | set(tools)
        left = [b for b in target if b not in gone]
        return left + [b for b in done["created_bodies"] if b not in left]

    def leaf(self, leaf: Leaf) -> list[str]:
        if leaf.kind != "mesh":
            try:
                bodies = self.run(self.steps(leaf))
                self.features[leaf.kind] += 1
                return bodies
            except ToolError as error:
                reason = str(error).splitlines()[0][:160]
                # Flat sides after all, so the reference must have them too.
                for node in [*leaf.source.walk(), *([leaf.turned_by] if leaf.turned_by else [])]:
                    node.smooth = False
                leaf = Leaf("mesh", leaf.source, reason=f"SolidCraft refused the {leaf.kind}: {reason}")
                self.render([leaf])
        if leaf.params["found"] is None:
            return []
        name = leaf.params["name"]
        bodies = self.run([
            ("file.insert_mesh", {"path": (self.work / f"{name}.obj").as_posix(), "name": f"{name}_import"}),
            ("mesh.convert", {"body": name, "name": f"{name}_solid"}),
        ])
        self.features["mesh"] += 1
        self.meshed.append(leaf.reason)
        return bodies

    def run(self, steps: list[tuple[str, dict]]) -> list[str]:
        created = self.session.batch(steps)[-1]["created_bodies"]
        if not created:
            raise ToolError("no body was made")
        return created

    def steps(self, leaf: Leaf) -> list[tuple[str, dict]]:
        p = leaf.params
        name = self.name(leaf.kind)
        made = {"operation": "new", "name": name, "body_name": name}
        if leaf.kind == "box":
            size = dict(zip(("length", "width", "height"), p["size"]))
            return [("solid.box", {**size, "corner": list(p["corner"]), **made})]
        if leaf.kind == "sphere":
            return [("solid.sphere", {"radius": p["radius"], "center": list(p["center"]), **made})]
        if leaf.kind in ("cylinder", "cone"):
            params = {"radius": p["radius"], "height": p["height"], "base": list(p["base"]), "axis": list(p["axis"])}
            if leaf.kind == "cone":
                params["top_radius"] = p["top"]
            return [(f"solid.{leaf.kind}", {**params, **made})]
        plane = {"origin": list(p["origin"]), "x_dir": list(p["x_dir"]), "y_dir": list(p["y_dir"])}
        steps = [("sketch.create", {"plane": plane, "name": f"{name}_sketch"})]
        if "radius" in p:
            steps.append(("sketch.circle.center", {"center": list(p["center"]), "radius": p["radius"]}))
        for loop in p.get("loops", []):
            steps.append(("sketch.line", {"points": [list(q) for q in loop], "closed": True}))
        steps.append(("sketch.finish", {}))
        if leaf.kind == "extrude":
            side = "positive" if p["distance"] > 0 else "negative"
            steps.append(("solid.extrude", {"distance": abs(p["distance"]), "direction": side, **made}))
        else:
            axis = {"origin": plane["origin"], "dir": plane["y_dir"]}
            steps.append(("solid.revolve", {"axis": axis, "angle": f"{p['angle']!r} deg", **made}))
        return steps


def reference_source(root: Node) -> str:
    """The design with many sides on every shape that was rebuilt as a true curve."""

    def arguments(node: Node) -> dict[str, Any]:
        return {**node.args, "$fn": REFERENCE_SIDES} if node.smooth else node.args

    return csg.write(root, arguments)
