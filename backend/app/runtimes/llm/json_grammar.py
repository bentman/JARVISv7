"""GBNF for the JSON schemas JARVIS constrains output with, for servers that only take a grammar."""

from __future__ import annotations

import json
from typing import Any

# llama.cpp rejects a grammar whose repetition bound reaches this.
_REPETITION_LIMIT = 2000
_TERMINALS = {
    "boolean": '("true" | "false")',
    "integer": '"-"? ("0" | [1-9] [0-9]{0,15})',
    "number": '"-"? ("0" | [1-9] [0-9]{0,15}) ("." [0-9]{1,15})?',
}
_CHARACTER = r'char ::= [^"\\\x00-\x1F] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F]{4})'


def schema_grammar(schema: dict[str, Any]) -> str:
    """Objects emit every declared property in order, which any such schema accepts."""
    rules: list[str] = []

    def rule(node: dict[str, Any]) -> str:
        name = f"r{len(rules)}"
        rules.append("")
        rules[int(name[1:])] = f"{name} ::= {expression(node)}"
        return name

    def expression(node: dict[str, Any]) -> str:
        if "enum" in node:
            return "(" + " | ".join(_literal(json.dumps(value)) for value in node["enum"]) + ")"
        kind = node.get("type")
        if kind in _TERMINALS:
            return _TERMINALS[kind]
        if kind == "string":
            return f'"\\"" char{_bounds(node, "minLength", "maxLength")} "\\""'
        if kind == "array" and isinstance(node.get("items"), dict):
            item = rule(node["items"])
            least, most = int(node.get("minItems", 0)), node.get("maxItems")
            if most == 0:
                return '"[]"'
            rest = {"minItems": max(least - 1, 0)}
            if most is not None:
                rest["maxItems"] = int(most) - 1
            body = f'{item} ("," ws {item}){_bounds(rest, "minItems", "maxItems")}'
            return f'"[" ws {body if least else f"({body})?"} ws "]"'
        if kind == "object" and node.get("properties"):
            members = ' "," ws '.join(
                f"{_literal(json.dumps(key) + ':')} ws {rule(value)}"
                for key, value in node["properties"].items()
            )
            return f'"{{" ws {members} ws "}}"'
        raise RuntimeError(f"schema-constrained generation does not support this schema: {kind!r}")

    root = rule(schema)
    return "\n".join([f"root ::= {root}", *rules, _CHARACTER, 'ws ::= " "?'])


def _bounds(node: dict[str, Any], minimum: str, maximum: str) -> str:
    least, most = int(node.get(minimum, 0)), node.get(maximum)
    least = min(least, _REPETITION_LIMIT - 1)
    if most is None or int(most) >= _REPETITION_LIMIT:
        return f"{{{least},}}" if least else "*"
    return f"{{{least},{int(most)}}}"


def _literal(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
