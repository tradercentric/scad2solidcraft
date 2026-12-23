// A mounting plate with an upright tube.
L = 120;       // plate length
W = 70;        // plate width
T = 6;         // plate thickness
inset = 8;     // hole centre to plate edge
corner = 5;    // corner radius
tube_od = 50;
tube_id = 40;
tube_h = 50;
$fn = 96;

module plate() {
    linear_extrude(T) union() {
        square([L - 2 * corner, W], center = true);
        square([L, W - 2 * corner], center = true);
        for (x = [-1, 1], y = [-1, 1])
            translate([x * (L / 2 - corner), y * (W / 2 - corner)]) circle(corner);
    }
}

difference() {
    union() {
        plate();
        cylinder(d = tube_od, h = T + tube_h);
    }
    translate([0, 0, -1]) cylinder(d = tube_id, h = T + tube_h + 2);
    for (x = [-1, 1], y = [-1, 1])
        translate([x * (L / 2 - inset), y * (W / 2 - inset), -1]) cylinder(d = 4.5, h = T + 2);
}