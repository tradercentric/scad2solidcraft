"""Convert small designs with the real programs and compare with OpenSCAD's result.

Skipped when OpenSCAD or solidcraft-cli is not installed. Each case gives a design, how
many flat-faced (mesh) parts it may need, and optionally the volume worked out by hand.
"""

import math
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from scad2solidcraft.cli import convert, main
from scad2solidcraft.convert import Builder, Planner
from scad2solidcraft.tools import ToolError, find_openscad, find_solidcraft

try:
    find_openscad()
    find_solidcraft()
    MISSING = ""
except ToolError as error:
    MISSING = str(error)

PI = math.pi
CASES = {
    # name: (design, mesh parts, exact volume or None)
    "cube": ("cube([1, 2, 3]);", 0, 6),
    "rotated cube": ("translate([5, 0, 2]) rotate([20, 30, 40]) cube([4, 5, 6], center = true);", 0, 120),
    "mirrored cube": ("mirror([1, 1, 0]) translate([1, 0, 0]) cube([4, 5, 6]);", 0, 120),
    "cylinder": ("rotate([90, 0, 30]) cylinder(h = 10, r = 3);", 0, 90 * PI),
    "centred cylinder": ("cylinder(h = 10, r = 3, center = true);", 0, 90 * PI),
    "scaled cylinder": ("scale([2, 2, 3]) cylinder(h = 1, r = 3);", 0, 108 * PI),
    "mirrored cone": ("mirror([0, 0, 1]) cylinder(h = 6, r1 = 1, r2 = 4);", 0, 42 * PI),
    "pointed cone": ("cylinder(h = 6, r1 = 3, r2 = 0);", 0, 18 * PI),
    "inverted cone": ("cylinder(h = 6, r1 = 0, r2 = 3);", 0, 18 * PI),
    "hexagon": ("rotate([0, 90, 0]) cylinder(h = 5, r = 2, $fn = 6);", 0, 5 * 6 * math.sqrt(3)),
    "hexagonal cone": ("cylinder(h = 5, r1 = 2, r2 = 1, $fn = 6);", 1, None),
    "oval": ("scale([1, 2, 1]) cylinder(h = 5, r = 2);", 1, None),
    "sphere": ("translate([1, 2, 3]) sphere(3);", 0, 36 * PI),
    "low sphere": ("sphere(3, $fn = 8);", 1, None),
    "difference": ("difference() { cube(10); translate([5, 5, -1]) cylinder(h = 12, r = 2); }", 0, 1000 - 40 * PI),
    "split by a cut": (
        "union() { difference() { cube([10, 4, 4]); translate([4, -1, -1]) cube([2, 6, 6]); } translate([8, 1, 3]) cube(2); }",
        0, 132,
    ),
    "cut a split part again": (
        "difference() { difference() { cube([10, 4, 4]); translate([4, -1, -1]) cube([2, 6, 6]); }"
        "translate([-1, 1, 1]) cube([20, 1, 1]); }", 0, 120,
    ),
    "intersection": ("intersection() { cube(4); translate([1, 1, 1]) cube(4); translate([2, 0, 0]) cube(9); }", 0, 18),
    "empty intersection": ("cube(1); intersection() { cube(2); translate([9, 0, 0]) cube(2); }", 0, 1),
    "intersection with nothing": ("cube(1); translate([5, 0, 0]) intersection() { cube(2); group(); }", 0, None),
    "difference from nothing": ("cube(1); difference() { group(); cube(3); }", 0, None),
    "touching at an edge": ("cube(2); translate([2, 2, 0]) cube(2);", 0, 16),
    "separate parts": ("for (x = [0:3]) translate([x * 5, 0, 0]) cube(2);", 0, 32),
    "extruded plate": (
        "linear_extrude(3) difference() { square([10, 8], center = true); circle(2); translate([3, 2]) square(1); }",
        0, 3 * (79 - 4 * PI),
    ),
    "polygon": ("linear_extrude(2, center = true) polygon([[0, 0], [4, 0], [0, 3]]);", 0, 12),
    "polygon with a hole": (
        "linear_extrude(2) polygon([[0,0],[9,0],[9,9],[0,9],[2,2],[5,2],[5,5],[2,5]], paths = [[0,1,2,3],[4,5,6,7]]);",
        0, 144,
    ),
    "flat transforms": ("linear_extrude(1) rotate(30) translate([5, 0]) scale([2, 1]) square(2);", 0, 8),
    "rounded outline": ("linear_extrude(2) offset(r = 1, $fn = 32) square([6, 4]);", 0, None),
    "text": ('linear_extrude(1) text("B8", size = 10);', 0, None),
    "rotated extrusion": ("rotate([70, 10, 20]) mirror([0, 1, 0]) linear_extrude(4) polygon([[0,0],[5,0],[1,3]]);", 0, 30),
    "ring": ("rotate_extrude() translate([5, 0]) circle(1);", 0, 10 * PI**2),
    "quarter turn": ("rotate_extrude(angle = 90) translate([3, 1]) square([2, 1]);", 0, 4 * PI),
    "backward turn": ("rotate_extrude(angle = -60) translate([3, 1]) square([2, 1]);", 0, 16 * PI / 6),
    "mirrored turn": ("mirror([1, 0, 0]) rotate([10, 20, 30]) rotate_extrude(angle = 90) translate([3, 0]) square(1);", 0, 7 * PI / 4),
    "turn on the axis": ("rotate_extrude() polygon([[0, 0], [3, 0], [0, 4]]);", 0, 12 * PI),
    "turned difference": ("rotate_extrude() translate([5, 0]) difference() { square(4, center = true); circle(1); }", 0, 10 * PI * (16 - PI)),
    "polyhedron": ("polyhedron([[0,0,0],[4,0,0],[0,4,0],[0,0,4]], [[0,1,2],[0,3,1],[1,3,2],[0,2,3]]);", 1, 64 / 6),
    "inside-out polyhedron": ("polyhedron([[0,0,0],[4,0,0],[0,4,0],[0,0,4]], [[0,2,1],[0,1,3],[1,2,3],[0,3,2]]);", 1, 64 / 6),
    "hull": ("difference() { hull() { sphere(3); translate([8, 0, 0]) sphere(2); } cylinder(h = 20, r = 1, center = true); }", 1, None),
    "minkowski": ("minkowski() { cube(3); sphere(1, $fn = 16); }", 1, None),
    "twisted": ("linear_extrude(4, twist = 30, slices = 4) square(3, center = true);", 1, None),
    "tapered": ("linear_extrude(4, scale = 0.5) square(4, center = true);", 1, 4 * (16 + 4 + 8) / 3),
    "sheared": ("multmatrix([[1,0,0.5,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]) cube(2);", 1, 8),
    "mesh of two pieces": ("hull() cube(1); translate([4, 0, 0]) hull() cube(1);", 2, 2),
    "modifiers": ("%cube(50); *cube(40); #cube(1); color(\"red\") translate([3, 0, 0]) cube(1);", 0, 2),
    "root modifier": ("cube(50); !cube(2);", 0, 8),
}


@unittest.skipIf(MISSING, MISSING)
class ConversionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)

        def run(job):
            number, design = job
            source = cls.folder / f"case_{number}.scad"
            source.write_text(design, encoding="utf-8")
            try:
                return convert(source, source.with_suffix(".sc"))
            except ToolError as error:
                return error

        with ThreadPoolExecutor(max_workers=4) as pool:
            cls.results = dict(zip(CASES, pool.map(run, enumerate(c[0] for c in CASES.values()))))

    def test_cases(self):
        for name, (_, meshes, volume) in CASES.items():
            with self.subTest(name):
                result = self.results[name]
                if isinstance(result, Exception):
                    self.fail(str(result))
                self.assertEqual(result.differences, [])
                self.assertEqual(len(result.meshed), meshes, result.meshed)
                self.assertTrue(result.output.stat().st_size)
                if volume is not None:
                    self.assertAlmostEqual(result.volume / volume, 1, delta=1e-4 if meshes else 1e-5)


@unittest.skipIf(MISSING, MISSING)
class BehaviourTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)

    def test_a_shape_that_renders_to_nothing(self):
        source = self.folder / "nothing.scad"
        source.write_text("cube(1); hull() { cube(0); }", encoding="utf-8")
        result = convert(source, self.folder / "nothing.sc")
        self.assertEqual((result.differences, result.meshed), ([], []))

    def test_a_refused_shape_falls_back_to_a_mesh(self):
        source = self.folder / "refused.scad"
        source.write_text("difference() { cube(9); cylinder(h = 20, r = 2, center = true); }", encoding="utf-8")
        steps = Builder.steps

        def refuse_cylinders(builder, leaf):
            return [("no.such.command", {})] if leaf.kind == "cylinder" else steps(builder, leaf)

        with mock.patch.object(Builder, "steps", refuse_cylinders):
            result = convert(source, self.folder / "refused.sc")
        self.assertEqual((result.differences, len(result.meshed)), ([], 1))

    def test_a_wrong_model_is_reported(self):
        source = self.folder / "wrong.scad"
        source.write_text("cube([1, 2, 3]);", encoding="utf-8")
        build = Planner._cube

        def too_long(planner, node, m):
            leaf = build(planner, node, m)
            leaf.params["size"][0] += 0.1
            return leaf

        with mock.patch.object(Planner, "_cube", too_long):
            result = convert(source, self.folder / "wrong.sc")
            self.assertEqual(main([str(source), "--force"]), 2)
        self.assertEqual(len(result.differences), 2, result.differences)

    def test_imported_file_beside_the_design(self):
        (self.folder / "part.stl").write_text(
            "solid t\n" + "".join(
                "facet normal 0 0 0\nouter loop\n" + "".join(f"vertex {v}\n" for v in f) + "endloop\nendfacet\n"
                for f in (("0 0 0", "0 6 0", "6 0 0"), ("0 0 0", "6 0 0", "0 0 6"), ("6 0 0", "0 6 0", "0 0 6"), ("0 0 0", "0 0 6", "0 6 0"))
            ) + "endsolid t\n"
        )
        source = self.folder / "importer.scad"
        source.write_text('import("part.stl"); translate([9, 0, 0]) cube(1);', encoding="utf-8")
        result = convert(source, self.folder / "importer.sc")
        self.assertEqual(result.differences, [])
        self.assertAlmostEqual(result.volume, 37, places=3)

    def test_errors(self):
        source = self.folder / "bad.scad"
        for design, message in (
            ("cube(1", "OpenSCAD failed"),
            ("square(1);", "no 3D shape"),
            ("include <no/such/library.scad>\ncube(1);", "--library"),
        ):
            with self.subTest(design), self.assertRaisesRegex(ToolError, message):
                source.write_text(design, encoding="utf-8")
                convert(source, self.folder / "bad.sc")
        self.assertFalse((self.folder / "bad.sc").exists())

    def test_existing_output_is_kept(self):
        source = self.folder / "keep.scad"
        source.write_text("cube(1);", encoding="utf-8")
        output = self.folder / "keep.sc"
        output.write_text("mine")
        self.assertEqual(main([str(source)]), 1)
        self.assertEqual(output.read_text(), "mine")


if __name__ == "__main__":
    unittest.main()