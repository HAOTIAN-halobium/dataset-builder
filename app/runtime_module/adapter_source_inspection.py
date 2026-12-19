"""Read COMPONENT material without importing it or requiring a native installation."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any


def resolve_python_binding(source: str | Path, module: str) -> Path:
    """Resolve only inside the selected source tree, without sys.path fallback."""
    root = Path(source).resolve()
    parts = module.split(".")
    if not module or not all(part.isidentifier() for part in parts):
        raise ValueError("COMPONENT module must be a dotted Python identifier")
    candidates = [root.joinpath(*parts).with_suffix(".py"), root.joinpath(*parts, "__init__.py")]
    if root.name == parts[-1]:
        candidates.append(root / "__init__.py")
    for index in range(len(parts) - 1):
        if root.name == parts[index]:
            candidates.extend([root.joinpath(*parts[index + 1:]).with_suffix(".py"),
                               root.joinpath(*parts[index + 1:], "__init__.py")])
    found = {p.resolve() for p in candidates if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root)}
    if len(found) != 1:
        raise ValueError("Select a source folder containing exactly one binding for " + module)
    binding = next(iter(found))
    base = binding.parent
    for _ in range(len(parts) if binding.name == "__init__.py" else len(parts) - 1):
        base = base.parent
    if len(parts) > 1 and not (base / parts[0]).resolve().is_relative_to(root):
        raise ValueError("Select source material containing the full Python parent package, then recheck the mapping")
    return binding


def inspect_component_sources(source: str | Path) -> dict[str, Any]:
    text = str(source).strip()
    root = Path(text).resolve() if text else None
    result: dict[str, Any] = dict(source_root=str(root or ""), source_available=False,
        files=[], documents=[], native_files=[], versions=[], component_loaded=False,
        inspection_mode="ast_only_no_import", message="Choose the manufacturer's COMPONENT material folder.")
    if root is None or not root.exists():
        return result
    result["source_available"] = True
    base = root if root.is_dir() else root.parent
    paths = sorted(root.rglob("*")) if root.is_dir() else [root]
    versions: set[str] = set()
    for path in paths:
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(base):
            continue
        relative = path.relative_to(base).as_posix()
        if "__pycache__" in path.parts:
            continue
        if path.suffix.lower() in {".pdf", ".h", ".hpp", ".c", ".cpp", ".md", ".txt"}:
            result["documents"].append(relative)
        if path.suffix.lower() != ".py":
            continue
        row: dict[str, Any] = dict(path=relative, definitions=[], parse_error=None)
        try:
            stat = path.stat()
            row.update(size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=relative)
            def visit(body: list[ast.stmt], prefix: str = "") -> None:
                for node in body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        row["definitions"].append(dict(symbol=prefix + node.name,
                            signature=ast.unparse(node.args), line=node.lineno))
                    elif isinstance(node, ast.ClassDef):
                        visit(node.body, prefix + node.name + ".")
            visit(tree.body)
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        versions.add(node.value.value)
        except (OSError, SyntaxError, UnicodeError) as exc:
            row["parse_error"] = str(exc)
        result["files"].append(row)
    result["versions"] = sorted(versions)
    result["message"] = (
        f"Inspected {len(result['files'])} Python files; {len(result['documents'])} supporting documents listed. "
        "Units, return codes and safe device operations still require source-backed mapping."
        if result["files"] else
        "No Python binding source was found. Only documents are listed. Provide an explicit mapping."
    )
    return result
