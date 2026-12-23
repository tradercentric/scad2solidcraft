# scad2solidcraft

Convert an [OpenSCAD](https://openscad.org) design into a
[SolidCraft](https://github.com/tangency-labs/solidcraft) design with real features in its
timeline: boxes, true cylinders, sketches, extrusions and cuts, not one imported mesh.

```
> py -m scad2solidcraft examples/mounting_plate.scad
Wrote mounting_plate.sc
  features: 1 cut, 10 cylinder, 2 extrude, 1 join
  bodies:   1
  volume:   77692.630 mm3 (OpenSCAD: 77686.966 mm3)
  check:    volume and size match OpenSCAD
```

Early version. Tested with SolidCraft 0.70.0 and OpenSCAD 2021.01 (Windows, Linux) and
2026 development snapshots (Windows, macOS).

## Get it

You need OpenSCAD and SolidCraft installed. Then either:

- **Download one file** for Windows, Linux or macOS from
  [Releases](https://github.com/tradercentric/scad2solidcraft/releases). Python is not needed.
  It is a command-line program: run it in a terminal, not by double-clicking.
  On Linux and macOS, first make it executable with `chmod +x`. The files are not signed, so
  Windows and macOS may warn about an unknown developer.
- **Or use Python 3.10 or newer.** Clone this repository and run `python -m scad2solidcraft`
  in its folder, or `pip install .` for a `scad2solidcraft` command.

## Use

```
scad2solidcraft model.scad                     writes model.sc
scad2solidcraft model.scad -o part.sc -f       choose the output, replacing it
scad2solidcraft gear.scad -L path/to/libraries find BOSL2 and other libraries there
scad2solidcraft plate.scad -D L=120            set an OpenSCAD variable
```

`examples/spurgear.scad` needs [BOSL2](https://github.com/BelfrySCAD/BOSL2): pass the folder that holds
`BOSL2` with `-L`.

The programs are looked for on `PATH` and in their usual folders. Set `OPENSCAD` or
`SOLIDCRAFT_CLI` to a program file to choose another one.

Exit codes: 0 converted and matching, 1 not converted, 2 converted but **not matching**
OpenSCAD's result (the file is written so you can look at it).

## How it works

1. OpenSCAD evaluates the design and exports a CSG tree. Loops, modules and libraries are
   worked out by OpenSCAD itself, so all of its language is supported.
2. Each shape becomes a SolidCraft feature, in a background SolidCraft session.
3. The volume and size are compared with OpenSCAD's own render.

| OpenSCAD | SolidCraft |
|---|---|
| `cube`, `cylinder`, `sphere` | box, cylinder, cone, sphere |
| `linear_extrude` | sketch and extrude; circles become cylinders |
| `rotate_extrude` | sketch and revolve |
| `union`, `difference`, `intersection` | combine |
| `text`, `offset`, 2D `hull` and other outlines | sketch of straight segments |
| `hull`, `minkowski`, `polyhedron`, twisted or tapered extrusions, ovals, imported meshes | flat-faced solid, listed as `flat-faced` in the output |

A round shape with `$fn` of 16 or more, or none, becomes a true curve. Lower values keep
their flat sides, so `$fn = 6` is still a hexagon. `--smooth-from` moves the limit.

## Another way

The [OpenSCAD Subset Importer](https://github.com/Hainlein4711/solidcraft-openscad-import)
plugin opens simple `.scad` files inside SolidCraft and does not need OpenSCAD. Use this
tool for libraries such as BOSL2, `rotate_extrude`, `hull`, `text` and the rest of the
language, or when you want the result checked against OpenSCAD.

## Limits

- **OpenSCAD variables do not become SolidCraft parameters.** The CSG tree holds only the
  final numbers. The features can be edited, but they do not follow a variable.
- Library shapes that arrive as polygons or polyhedra (gears, many BOSL2 shapes) keep the
  straight segments OpenSCAD gave them.
- Detailed flat-faced parts are slow: a herringbone gear with 100-sided detail took about
  45 seconds.
- Colours are ignored, and flat (2D) designs are not converted.
- OpenSCAD writes about six significant digits, so rotated parts can be off by about a
  millionth of their size.
- The comparison covers volume and overall size. It would not notice a feature moved to
  another place inside the part.

## Tests

```
python -m unittest
```

The conversion tests run both programs and are skipped if either is missing.

## Licence

MIT. Not affiliated with OpenSCAD or SolidCraft. Written with the help of AI (Claude).