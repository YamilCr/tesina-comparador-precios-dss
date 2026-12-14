"""Shared parsing for public VTEX category trees."""

from typing import Any
import unicodedata


def leaf_category_paths(tree: Any, *, consumption_only: bool = False) -> list[tuple[str, ...]]:
    if not isinstance(tree, list):
        return []
    leaves: list[tuple[str, ...]] = []

    def walk(nodes: list, prefix: tuple[str, ...]) -> None:
        for node in nodes:
            if not isinstance(node, dict) or node.get("id") is None:
                continue
            path = (*prefix, str(node["id"]))
            children = node.get("children") or []
            if children:
                walk(children, path)
            else:
                leaves.append(path)

    if consumption_only:
        allowed = ("almacen", "bebida", "fresco", "lacteo", "carne", "fruta", "verdura",
                   "limpieza", "perfumer", "higiene", "mascota", "congelado", "panader",
                   "fiambr", "desayuno", "sin tacc", "cuidado personal", "queso", "pescad")
        tree = [node for node in tree if isinstance(node, dict) and any(
            token in "".join(c for c in unicodedata.normalize("NFKD", str(node.get("name", "")).casefold())
                             if not unicodedata.combining(c)) for token in allowed
        )]
    walk(tree, ())
    return leaves
