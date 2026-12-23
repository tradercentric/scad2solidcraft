"""Small vector, matrix and mesh helpers (no dependencies)."""

from __future__ import annotations

import math
from dataclasses import dataclass

Vec = tuple[float, ...]
Matrix = tuple[tuple[float, ...], ...]

IDENTITY3: Matrix = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
IDENTITY4: Matrix = ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))

# CSG files hold about six significant digits, so directions are only that exact.
ANGLE_TOL = 2e-5


def matmul(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(x * y for x, y in zip(row, col)) for col in zip(*b)) for row in a)


def dot(a: Vec, b: Vec) -> float:
    return sum(x * y for x, y in zip(a, b))


def cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def scaled(a: Vec, k: float) -> Vec:
    return tuple(x * k for x in a)


def add(a: Vec, b: Vec) -> Vec:
    return tuple(x + y for x, y in zip(a, b))


def length(a: Vec) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Vec) -> Vec:
    """Unit vector, with components that are zero or one but for rounding made exact."""
    n = length(a)
    out = []
    for x in a:
        x /= n
        nearest = round(x)
        out.append(float(nearest) if abs(x - nearest) < 1e-9 else x)
    return tuple(out)


def column(m: Matrix, i: int) -> Vec:
    return tuple(m[r][i] for r in range(3))


def apply(m: Matrix, p: Vec) -> Vec:
    return tuple(dot(m[r][:-1], p) + m[r][-1] for r in range(len(p)))


def square_to(a: Vec, b: Vec) -> bool:
    return abs(dot(a, b)) <= ANGLE_TOL * length(a) * length(b)


def same(a: float, b: float) -> bool:
    return abs(a - b) <= ANGLE_TOL * max(abs(a), abs(b))


@dataclass
class Frame:
    """How a matrix places the z = 0 plane: an orthonormal sketch plane, the map from
    local (x, y) into it, and the signed scale of local z along the plane's normal."""

    origin: Vec
    x_dir: Vec
    y_dir: Vec
    normal: Vec
    flat: Matrix  # 2x2
    z_scale: float

    def point(self, p: Vec) -> Vec:
        return tuple(row[0] * p[0] + row[1] * p[1] for row in self.flat)

    def world(self, p: Vec, z: float = 0.0) -> Vec:
        """World position of local (x, y, z)."""
        u, v = self.point(p)
        return tuple(
            o + u * a + v * b + z * self.z_scale * n
            for o, a, b, n in zip(self.origin, self.x_dir, self.y_dir, self.normal)
        )

    @property
    def circle_scale(self) -> float | None:
        """The factor a circle grows by, or None when it would become an ellipse."""
        a, b = zip(*self.flat)
        return length(a) if square_to(a, b) and same(length(a), length(b)) else None


def frame(m: Matrix) -> Frame | None:
    """The frame of a 4x4 matrix, or None when it flattens or shears z."""
    x, y, z = (column(m, i) for i in range(3))
    normal = cross(x, y)
    if length(normal) <= 1e-12 * max(length(x) * length(y), 1e-30) or length(z) == 0:
        return None
    if not (square_to(z, x) and square_to(z, y)):
        return None
    n = unit(normal)
    x_dir = unit(x)
    y_dir = unit(cross(n, x_dir))
    flat = ((dot(x, x_dir), dot(y, x_dir)), (0.0, dot(y, y_dir)))
    return Frame(column(m, 3), x_dir, y_dir, n, flat, dot(z, n))


def fragments(radius: float, fn: float, fa: float, fs: float) -> int:
    """How many sides OpenSCAD gives a circle."""
    if radius < 1e-9:
        return 3
    if fn > 0:
        return max(int(fn), 3)
    return int(math.ceil(max(min(360.0 / fa, radius * 2 * math.pi / fs), 5)))


def regular_polygon(radius: float, sides: int) -> list[Vec]:
    step = 2 * math.pi / sides
    return [(radius * math.cos(i * step), radius * math.sin(i * step)) for i in range(sides)]


def clean_loop(points: list[Vec], tol: float = 1e-7) -> list[Vec]:
    """The loop without repeated points; empty when nothing with an area is left."""
    out: list[Vec] = []
    for p in points:
        if not out or math.dist(p, out[-1]) > tol:
            out.append((float(p[0]), float(p[1])))
    while len(out) > 1 and math.dist(out[0], out[-1]) <= tol:
        out.pop()
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(out, out[1:] + out[:1])) / 2
    return out if len(out) >= 3 and abs(area) > tol * tol else []


@dataclass
class Mesh:
    vertices: list[Vec]
    faces: list[tuple[int, ...]]

    @classmethod
    def from_off(cls, text: str) -> "Mesh":
        rows = [line.split() for line in text.splitlines() if line.strip() and not line.startswith("#")]
        # The counts follow OFF on the same line or on the next, depending on the version.
        rows = ([rows[0][1:]] if len(rows[0]) > 1 else []) + rows[1:]
        count, faces = int(rows[0][0]), int(rows[0][1])
        return cls(
            [tuple(float(x) for x in row[:3]) for row in rows[1:count + 1]],
            [tuple(int(i) for i in row[1:int(row[0]) + 1]) for row in rows[count + 1:count + faces + 1]],
        )

    def to_obj(self) -> str:
        lines = ["v {!r} {!r} {!r}".format(*v) for v in self.vertices]
        lines += ["f " + " ".join(str(i + 1) for i in face) for face in self.faces]
        return "\n".join(lines) + "\n"

    @property
    def volume(self) -> float:
        total = 0.0
        for face in self.faces:
            a = self.vertices[face[0]]
            for i in range(1, len(face) - 1):
                total += dot(a, cross(self.vertices[face[i]], self.vertices[face[i + 1]]))
        return abs(total) / 6  # a polyhedron written inside out is still the same solid

    @property
    def bounds(self) -> tuple[Vec, Vec]:
        used = [self.vertices[i] for face in self.faces for i in face]
        axes = list(zip(*used))
        return tuple(min(a) for a in axes), tuple(max(a) for a in axes)

    def bottom_loops(self) -> list[list[Vec]]:
        """The outlines of the faces lying on z = 0."""
        following: dict[int, list[int]] = {}
        edges = set()
        for face in self.faces:
            if all(abs(self.vertices[i][2]) < 1e-9 for i in face):
                edges.update(zip(face, face[1:] + face[:1]))
        for a, b in edges:
            if (b, a) not in edges:
                following.setdefault(a, []).append(b)
        loops = []
        while following:
            start = next(iter(following))
            loop, at = [], start
            while at in following:
                loop.append(self.vertices[at][:2])
                nexts = following[at]
                at_next = nexts.pop()
                if not nexts:
                    del following[at]
                at = at_next
            loops.append(loop)
        return loops
