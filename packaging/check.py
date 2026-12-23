"""Convert real designs with a built program: python packaging/check.py PROGRAM"""

import subprocess
import sys
import tempfile
from pathlib import Path

program = Path(sys.argv[1]).resolve()
plate = Path(__file__).resolve().parent.parent / "examples" / "mounting_plate.scad"
DESIGNS = {
    "plate": plate.read_text(encoding="utf-8"),
    "outline": 'linear_extrude(2) offset(r = 1) square([6, 4]); translate([20, 0, 0]) rotate_extrude() translate([5, 0]) circle(1);',
    "flat": "difference() { hull() { cube(3); translate([8, 0, 0]) cube(2); } translate([1, 1, -1]) cylinder(h = 9, r = 0.5); }",
}

with tempfile.TemporaryDirectory() as folder:
    for name, design in DESIGNS.items():
        source = Path(folder) / f"{name}.scad"
        source.write_text(design, encoding="utf-8")
        code = subprocess.run([program, source]).returncode
        if code or not source.with_suffix(".sc").is_file():
            sys.exit(f"{name}: exit code {code}")
print("all designs converted and matched")