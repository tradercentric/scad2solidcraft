"""Read and write OpenSCAD's CSG format.

`openscad -o model.csg model.scad` evaluates a design completely: variables, loops,
modules and libraries are gone, and only primitives, transforms and booleans remain.
CSG text is itself valid OpenSCAD, so any part of the tree can be written back out
and rendered by OpenSCAD.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable


class CsgError(ValueError):
    """The CSG text could not be read."""


@dataclass
class Node:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)
    modifier: str = ""
    # Set by the converter on round shapes it rebuilds as true curves.
    smooth: bool = False

    def walk(self):
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))


TOKEN = re.compile(
    r"""\s+|//[^\n]*|/\*.*?\*/
      |(?P<string>"(?:[^"\\]|\\.)*")
      |(?P<number>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)
      |(?P<name>[-+]?\$?[A-Za-z_]\w*)
      |(?P<punct>[\[\]{}(),;=%\#!*:])""",
    re.VERBOSE | re.DOTALL,
)
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
WORDS = {
    "true": True,
    "false": False,
    "undef": None,
    "inf": float("inf"),
    "-inf": float("-inf"),
    "nan": float("nan"),
}


def _tokens(text: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match:
            line = text.count("\n", 0, pos) + 1
            raise CsgError(f"line {line}: unexpected character {text[pos]!r}")
        pos = match.end()
        kind = match.lastgroup
        if kind == "number":
            out.append((kind, float(match.group())))
        elif kind == "string":
            body = match.group()[1:-1]
            out.append((kind, re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[0]), body)))
        elif kind:
            out.append((kind, match.group()))
    out.append(("end", None))
    return out


class _Parser:
    def __init__(self, text: str):
        self.tokens = _tokens(text)
        self.pos = 0

    def peek(self) -> tuple[str, Any]:
        return self.tokens[self.pos]

    def take(self) -> tuple[str, Any]:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def accept(self, punct: str) -> bool:
        if self.peek() == ("punct", punct):
            self.pos += 1
            return True
        return False

    def expect(self, punct: str) -> None:
        token = self.take()
        if token != ("punct", punct):
            raise CsgError(f"expected {punct!r}, found {token[1]!r}")

    def value(self) -> Any:
        kind, val = self.take()
        if kind in ("number", "string"):
            return val
        if kind == "name" and val in WORDS:
            return WORDS[val]
        if (kind, val) == ("punct", "["):
            items = []
            while not self.accept("]"):
                items.append(self.value())
                if not self.accept(","):
                    self.expect("]")
                    break
            return items
        raise CsgError(f"expected a value, found {val!r}")

    def arguments(self) -> dict[str, Any]:
        args: dict[str, Any] = {}
        self.expect("(")
        while not self.accept(")"):
            if self.peek()[0] == "name" and self.tokens[self.pos + 1] == ("punct", "="):
                key = self.take()[1]
                self.pos += 1
            else:
                key = str(len(args))  # positional, as multmatrix([...]) and color([...])
            args[key] = self.value()
            if not self.accept(","):
                self.expect(")")
                break
        return args

    def document(self) -> list[Node]:
        # An explicit stack: library code easily nests hundreds of groups.
        root = Node("group")
        stack = [root]
        while True:
            kind, val = self.peek()
            if kind == "end":
                if len(stack) != 1:
                    raise CsgError("the file ends inside a block")
                return root.children
            if self.accept("}"):
                if len(stack) == 1:
                    raise CsgError("unmatched '}'")
                stack.pop()
                continue
            if self.accept(";"):
                continue
            modifier = ""
            while kind == "punct" and val in "%#!*":
                modifier += val
                self.pos += 1
                kind, val = self.peek()
            if kind != "name":
                raise CsgError(f"expected a shape, found {val!r}")
            self.pos += 1
            if self.accept("="):  # a top-level setting such as $fn = 100;
                self.value()
                continue
            node = Node(val, self.arguments(), modifier=modifier)
            stack[-1].children.append(node)
            if self.accept("{"):
                stack.append(node)
            else:
                self.expect(";")


def parse(text: str) -> Node:
    """The design as one `group` node."""
    return Node("group", children=_Parser(text).document())


def _format(value: Any) -> str:
    if value is None:
        return "undef"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if value != value:
            return "(0/0)"
        if value in (float("inf"), float("-inf")):
            return "(1/0)" if value > 0 else "(-1/0)"
        return repr(int(value)) if value == int(value) and abs(value) < 1e15 else repr(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return '"' + escaped.replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r") + '"'
    return "[" + ", ".join(_format(v) for v in value) + "]"


def write(node: Node, arguments: Callable[[Node], dict[str, Any]] | None = None) -> str:
    """OpenSCAD source for a node. `arguments` can replace a node's arguments."""
    out: list[str] = []
    stack: list[Node | str] = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            continue
        args = arguments(item) if arguments else item.args
        text = ", ".join(v if k.isdigit() else f"{k} = {v}" for k, v in ((k, _format(v)) for k, v in args.items()))
        modifier = "%" if "%" in item.modifier else ""
        if item.children:
            out.append(f"{modifier}{item.name}({text}) {{\n")
            stack.append("}\n")
            stack.extend(reversed(item.children))
        else:
            out.append(f"{modifier}{item.name}({text});\n")
    return "".join(out)


def isolate_root(root: Node) -> Node:
    """Apply OpenSCAD's `!` modifier: only the first marked subtree is the design."""
    for node in root.walk():
        if "!" in node.modifier:
            return Node("group", children=[replace(node, modifier="")])
    return root
