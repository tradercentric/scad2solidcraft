"""Command line: scad2solidcraft model.scad [-o model.sc]"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, csg
from .convert import Builder, Planner, reference_source
from .tools import OpenScad, SolidCraft, ToolError

VOLUME_TOLERANCE = 0.002  # relative; a 180-sided circle is 0.02 % smaller than a true one
SIZE_TOLERANCE = 0.001  # of the longest side


@dataclass
class Result:
    output: Path
    features: Counter
    meshed: list[str]
    bodies: int
    volume: float
    reference_volume: float
    differences: list[str]
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences


def convert(
    source: Path, output: Path, *, libraries: list[Path] | None = None, defines: list[str] | None = None,
    smooth_from: int = 16, timeout: float = 300,
) -> Result:
    """Convert an OpenSCAD file, then check the result against OpenSCAD's own."""
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_file():
        raise ToolError(f"{source} does not exist")
    scad = OpenScad(libraries, timeout)
    with tempfile.TemporaryDirectory(prefix="scad2solidcraft-") as folder:
        work = Path(folder).resolve()
        tree_file = work / "design.csg"
        if source.suffix.lower() == ".csg":
            text = source.read_text(encoding="utf-8")
        else:
            if not scad.export(source, tree_file, defines):
                raise ToolError("the design is empty")
            text = tree_file.read_text(encoding="utf-8")
        root = csg.isolate_root(csg.parse(text))
        for node in root.walk():  # the parts are rendered from another folder
            if isinstance(node.args.get("file"), str):
                node.args["file"] = (source.parent / node.args["file"]).as_posix()

        planner = Planner(scad, work, smooth_from)
        plan = planner.plan(root)
        if plan is None:
            raise ToolError("the design holds no 3D shape")
        with SolidCraft([work, output.parent], timeout) as session:
            builder = Builder(session, scad, work)
            built = builder.build(plan)
            reference = scad.mesh(reference_source(root), work / "reference.obj")
            if reference is None:
                raise ToolError("the design is empty")
            if not built:
                raise ToolError("nothing was left after the cuts, but OpenSCAD's result is not empty")
            measured = session.measure()
            session.batch([("file.save", {"path": str(output), "overwrite": True})])

    bodies = measured["bodies"]
    volume = measured["total"]["volume_mm3"]
    low = [min(b["bbox"]["min"][i] for b in bodies) for i in range(3)]
    high = [max(b["bbox"]["max"][i] for b in bodies) for i in range(3)]
    want_low, want_high = reference.bounds
    differences = []
    if not all(b["closed"] for b in bodies):
        differences.append("a body is not closed")
    if abs(volume - reference.volume) > VOLUME_TOLERANCE * abs(reference.volume):
        differences.append(f"volume is {volume:.3f} mm3, OpenSCAD's is {reference.volume:.3f} mm3")
    allowed = max(SIZE_TOLERANCE * max(h - l for l, h in zip(want_low, want_high)), 0.001)
    for axis, *ends in zip("XYZ", low, high, want_low, want_high):
        if abs(ends[0] - ends[2]) > allowed or abs(ends[1] - ends[3]) > allowed:
            differences.append("{} runs {:.3f} to {:.3f} mm, OpenSCAD's {:.3f} to {:.3f} mm".format(axis, *ends))
    return Result(
        output, builder.features, builder.meshed, len(bodies), volume, reference.volume, differences, planner.warnings,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scad2solidcraft", description="Convert an OpenSCAD design to a SolidCraft design with editable features.",
    )
    parser.add_argument("source", type=Path, help="an OpenSCAD .scad or .csg file")
    parser.add_argument("-o", "--output", type=Path, help="the SolidCraft file to write (default: the source name with .sc)")
    parser.add_argument("-f", "--force", action="store_true", help="replace the output file if it exists")
    parser.add_argument("-L", "--library", type=Path, action="append", metavar="DIR", help="a folder holding OpenSCAD libraries; repeatable")
    parser.add_argument("-D", "--define", action="append", metavar="NAME=VALUE", help="set an OpenSCAD variable; repeatable")
    parser.add_argument("--smooth-from", type=int, default=16, metavar="N", help="$fn values from N up mean a true circle; lower ones keep their flat sides (default 16)")
    parser.add_argument("--timeout", type=float, default=300, metavar="SECONDS", help="longest wait for one OpenSCAD or SolidCraft step (default 300)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    output = args.output or args.source.with_suffix(".sc")
    if output.exists() and not args.force:
        print(f"error: {output} exists; use --force to replace it", file=sys.stderr)
        return 1
    if not output.resolve().parent.is_dir():
        print(f"error: the folder {output.resolve().parent} does not exist", file=sys.stderr)
        return 1
    try:
        result = convert(
            args.source, output, libraries=args.library, defines=args.define,
            smooth_from=args.smooth_from, timeout=args.timeout,
        )
    except (ToolError, csg.CsgError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Wrote {result.output}")
    print("  features: " + ", ".join(f"{n} {kind}" for kind, n in sorted(result.features.items())))
    print(f"  bodies:   {result.bodies}")
    print(f"  volume:   {result.volume:.3f} mm3 (OpenSCAD: {result.reference_volume:.3f} mm3)")
    for warning in result.warnings:
        print(f"  note: {warning}")
    for reason, count in Counter(result.meshed).items():
        print(f"  flat-faced: {reason}" + (f" (x{count})" if count > 1 else ""))
    if result.ok:
        print("  check:    volume and size match OpenSCAD")
        return 0
    for difference in result.differences:
        print(f"  MISMATCH: {difference}", file=sys.stderr)
    return 2
