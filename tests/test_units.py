"""Tests that need neither OpenSCAD nor SolidCraft."""

import math
import unittest

from scad2solidcraft import csg, geom
from scad2solidcraft.convert import Leaf, Op, Planner, combine, reference_source


class CsgTest(unittest.TestCase):
    def test_values(self):
        node = csg.parse('x($fn = 0, a = [[1, -2.5e-3], []], s = "a\\"b\\\\", t = true, u = undef);').children[0]
        self.assertEqual(node.args, {"$fn": 0, "a": [[1, -0.0025], []], "s": 'a"b\\', "t": True, "u": None})

    def test_round_trip(self):
        text = '%group() {\nmultmatrix([[1, 0], [0, 1]]) {\ncube(size = [1, 2, 3], center = false);\n}\ntext(text = "a\\nb");\n}\n'
        self.assertEqual(csg.write(csg.parse(text).children[0]), text)

    def test_deep_nesting(self):
        depth = 5000
        root = csg.parse("group() {" * depth + "cube(size = [1, 1, 1]);" + "}" * depth)
        self.assertEqual(sum(1 for _ in root.walk()), depth + 2)
        self.assertEqual(csg.write(root).count("group"), depth + 1)

    def test_errors(self):
        for bad in ("cube(", "group() { cube();", "cube(); }", "cube(size = );", "?"):
            with self.subTest(bad), self.assertRaises(csg.CsgError):
                csg.parse(bad)

    def test_root_modifier(self):
        root = csg.isolate_root(csg.parse("cube(size = [1, 1, 1]); group() { !sphere(r = 2); }"))
        self.assertEqual([n.name for n in root.walk()], ["group", "sphere"])


class GeometryTest(unittest.TestCase):
    def test_fragments(self):
        self.assertEqual(geom.fragments(10, 6, 12, 2), 6)
        self.assertEqual(geom.fragments(10, 0, 12, 2), 30)
        self.assertEqual(geom.fragments(1, 0, 12, 2), 5)

    def test_frame(self):
        self.assertIsNone(geom.frame(((1, 0, 0.5, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))))
        mirrored = geom.frame(((-2, 0, 0, 5), (0, 2, 0, 0), (0, 0, 2, 0), (0, 0, 0, 1)))
        self.assertAlmostEqual(mirrored.circle_scale, 2)
        self.assertEqual(mirrored.world((1, 1), 3), (3, 2, 6))

    def test_mesh(self):
        rest = "4 4 0\n0 0 0\n1 0 0\n0 1 0\n0 0 1\n3 0 2 1 9 9 9\n3 0 1 3\n3 1 2 3\n3 0 3 2\n"
        mesh = geom.Mesh.from_off("OFF\n" + rest)
        self.assertEqual(mesh, geom.Mesh.from_off("OFF " + rest))
        self.assertIn("v 0.0 0.0 1.0\nf 1 3 2\n", mesh.to_obj())
        self.assertAlmostEqual(mesh.volume, 1 / 6)
        self.assertEqual(mesh.bounds, ((0, 0, 0), (1, 1, 1)))
        self.assertEqual(sorted(mesh.bottom_loops()[0]), [(0, 0), (0, 1), (1, 0)])


class PlanTest(unittest.TestCase):
    def plan(self, text):
        self.root = csg.parse(text)
        return Planner(scad=None, work=None).plan(self.root)

    def test_combine(self):
        a, b, c = "abc"
        self.assertEqual(combine("union", [None, a, None]), a)
        self.assertIsNone(combine("difference", [None, a]))
        self.assertIsNone(combine("intersection", [a, None]))
        self.assertEqual(combine("difference", [a, None]), a)
        self.assertEqual(combine("difference", [a, Op("union", [b, c])]), Op("difference", [a, b, c]))

    def test_facets(self):
        cylinder = "cylinder($fn = %d, $fa = 12, $fs = 2, h = 5, r1 = 2, r2 = 2, center = false);"
        self.assertEqual(self.plan(cylinder % 0).kind, "cylinder")
        self.assertEqual(self.plan(cylinder % 64).kind, "cylinder")
        hexagon = self.plan(cylinder % 6)
        self.assertEqual((hexagon.kind, len(hexagon.params["loops"][0])), ("extrude", 6))

    def test_flat_booleans_become_solid_ones(self):
        plan = self.plan(
            "linear_extrude(height = 4) { difference() { square(size = [9, 9], center = true);"
            "circle($fn = 0, $fa = 12, $fs = 2, r = 1); } }"
        )
        self.assertEqual((plan.kind, [p.kind for p in plan.parts]), ("difference", ["extrude", "cylinder"]))

    def test_reference_is_round_only_where_the_model_is(self):
        self.plan(
            "sphere($fn = 0, $fa = 12, $fs = 2, r = 1);"
            "hull() { sphere($fn = 0, $fa = 12, $fs = 2, r = 1); }"
        )
        text = reference_source(self.root)
        self.assertEqual((text.count("$fn = 180"), text.count("$fn = 0")), (1, 1))

    def test_background_and_flat_shapes_are_left_out(self):
        self.assertIsNone(self.plan("%cube(size = [1, 1, 1], center = false); square(size = [1, 1]);"))

    def test_mirrored_box(self):
        plan = self.plan("multmatrix([[-1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]) { cube(size = [1, 2, 3]); }")
        self.assertIsInstance(plan, Leaf)
        self.assertEqual((plan.params["corner"], plan.params["size"]), ([-1, 0, 0], [1, 2, 3]))


if __name__ == "__main__":
    unittest.main()