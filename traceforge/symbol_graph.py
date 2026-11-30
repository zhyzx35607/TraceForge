"""Bounded source symbol graph over files admitted by the repository index."""
from __future__ import annotations

import ast
import re
from collections import defaultdict, deque
from pathlib import PurePosixPath

_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs"}
_TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|'
    r'`(?:\\.|[^`\\])*`|[A-Za-z_$][\w$]*|=>|::|[^\s]'
)
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*\Z")


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


class _Python(ast.NodeVisitor):
    def __init__(self):
        self.definitions = []
        self.references = []
        self.imports = {}
        self.scope = []

    def definition(self, node):
        self.scope.append(node.name)
        self.definitions.append((".".join(self.scope), node.lineno))
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = definition

    def visit_Import(self, node):
        for alias in node.names:
            self.imports[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]

    def visit_ImportFrom(self, node):
        prefix = "." * node.level + (node.module or "")
        for alias in node.names:
            self.imports[alias.asname or alias.name] = prefix + ("" if prefix.endswith(".") else ".") + alias.name

    def visit_Call(self, node):
        name = _name(node.func)
        if self.scope and name:
            self.references.append((".".join(self.scope), name, node.lineno))
        self.generic_visit(node)


def _lexical(source, suffix):
    tokens = []
    line, cursor = 1, 0
    for match in _TOKEN.finditer(source):
        line += source.count("\n", cursor, match.start())
        value = match.group()
        if not value.startswith(("//", "/*", '"', "'", "`")):
            tokens.append((value, line))
        line += value.count("\n")
        cursor = match.end()
    definitions, references = [], []
    declarations = {"function", "class", "interface", "type", "const", "let", "enum", "struct", "fn", "func"}
    if suffix == ".go":
        declarations = {"func", "type", "const", "var"}
    scopes = []
    braces = parens = 0
    pending = None
    for index, (token, line) in enumerate(tokens[:-1]):
        following = tokens[index + 1][0]
        if token in declarations and following != "{":
            position = index + 1
            if following == "*" or (suffix == ".go" and token == "func" and following == "("):
                while position < len(tokens) and tokens[position][0] not in {")", "{"}:
                    position += 1
                position += 1
            if position < len(tokens) and _IDENTIFIER.fullmatch(tokens[position][0]):
                name = tokens[position][0]
                definitions.append((name, line))
                pending = name if token in {"func", "fn", "function", "class", "const", "let"} else None
        if token == "(":
            parens += 1
        if token == ")":
            parens -= 1
        if token == "{":
            braces += 1
            if pending and parens == 0:
                scopes.append((braces, pending))
                pending = None
        if token == "}":
            if scopes and scopes[-1][0] == braces:
                scopes.pop()
            braces -= 1
            pending = None
        if token == ";" and parens == 0:
            pending = None
        previous = tokens[index - 1][0] if index else ""
        if scopes and following == "(" and _IDENTIFIER.fullmatch(token) and previous not in declarations:
            references.append((scopes[-1][1], token, line))
    return definitions, references


class SymbolGraph:
    def __init__(self, sources):
        self.nodes = {}
        self.edges = set()
        by_name, by_qualified = defaultdict(list), defaultdict(list)
        references = []
        for path, source in sources:
            suffix = PurePosixPath(path).suffix
            if suffix not in _SUFFIXES:
                continue
            module = ".".join(PurePosixPath(path).with_suffix("").parts).removesuffix(".__init__")
            imports = {}
            if suffix == ".py":
                visitor = _Python()
                try:
                    visitor.visit(ast.parse(source))
                except (SyntaxError, RecursionError, ValueError):
                    continue
                definitions, refs, imports = visitor.definitions, visitor.references, visitor.imports
            else:
                definitions, refs = _lexical(source, suffix)
            local = {}
            for name, line in definitions:
                key = f"{path}:{line}:{name}"
                self.nodes[key] = {"id": key, "name": name, "path": path, "line": line}
                by_name[name.rsplit(".", 1)[-1]].append(key)
                by_qualified[f"{module}.{name}"].append(key)
                local[name] = key
            for caller, name, _ in refs:
                if caller in local:
                    references.append((local[caller], name, local, module, imports, suffix))
        for caller, name, local, module, imports, suffix in references:
            head, _, tail = name.partition(".")
            if head in imports:
                qualified = imports[head] + (f".{tail}" if tail else "")
                if qualified.startswith("."):
                    levels = len(qualified) - len(qualified.lstrip("."))
                    base = module.split(".")
                    if not self.nodes[caller]["path"].endswith("/__init__.py"):
                        base.pop()
                    qualified = ".".join(base[:max(0, len(base) - levels + 1)] + [qualified.lstrip(".")])
                targets = by_qualified[qualified]
            elif name in local:
                targets = [local[name]]
            elif head in {"self", "cls"} and "." in self.nodes[caller]["name"]:
                owner = self.nodes[caller]["name"].rsplit(".", 1)[0]
                targets = [local[f"{owner}.{tail}"]] if f"{owner}.{tail}" in local else []
            else:
                targets = by_name[name] if suffix != ".py" else []
            if len(targets) == 1:
                self.edges.add((caller, targets[0]))

    def trace(self, symbol_name: str, depth: int = 2) -> dict:
        if not isinstance(symbol_name, str) or not re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", symbol_name) or len(symbol_name) > 120:
            raise ValueError("Invalid symbol name")
        if type(depth) is not int or not 0 <= depth <= 4:
            raise ValueError("Depth must be an integer between 0 and 4")
        adjacent = defaultdict(set)
        for source, target in self.edges:
            adjacent[source].add(target)
            adjacent[target].add(source)
        queue = deque((key, 0) for key, node in self.nodes.items()
                      if node["name"] == symbol_name or node["name"].endswith("." + symbol_name))
        seen = {}
        while queue and len(seen) < 24:
            key, distance = queue.popleft()
            if key in seen:
                continue
            seen[key] = self.nodes[key]
            if distance < depth:
                queue.extend((other, distance + 1) for other in sorted(adjacent[key]) if other not in seen)
        return {"symbol": symbol_name, "nodes": list(seen.values()),
                "edges": [{"source": source, "target": target} for source, target in sorted(self.edges)
                          if source in seen and target in seen][:72]}
