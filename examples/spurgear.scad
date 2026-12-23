include <BOSL2/std.scad>
include <BOSL2/gears.scad>

$fn=100;

//spur_gear(mod=2, teeth=20, thickness=5, shaft_diam=8);
//translate([0,0,5])spur_gear(mod=2, teeth=10, thickness=10, shaft_diam=8);

spur_gear(
    circ_pitch=5, teeth=20, thickness=5, shaft_diam=8,
    helical=30, herringbone=true, slices=5
);