"""检测拆分或重构后漏导入、只在运行到才暴露的 NameError。"""
import ast
import builtins
import dis
import types
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent / "backend"

# 导入系统自动注入的模块级名字，不算未解析
MODULE_DUNDERS = {
    "__file__",
    "__name__",
    "__doc__",
    "__package__",
    "__spec__",
    "__loader__",
    "__builtins__",
    "__annotations__",
    "__debug__",
}

# 纯静态白名单，一般无需使用
ALLOWED_UNRESOLVED = {}


def _module_level_names(tree: ast.Module) -> set:
    """收集模块顶层绑定的名字（含 if/try/with/for 内，但不进函数和类）。"""
    names = set(MODULE_DUNDERS)

    def bind_target(target):
        for sub in ast.walk(target):
            if isinstance(sub, ast.Name):
                names.add(sub.id)

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(child.name)
                continue                              # 不进函数/类体
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                for alias in child.names:
                    if alias.name == "*":
                        continue
                    names.add(alias.asname or alias.name.split(".")[0])
                continue
            if isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    bind_target(target)
            elif isinstance(child, (ast.For, ast.AsyncFor, ast.comprehension)):
                bind_target(child.target)
            elif isinstance(child, (ast.With, ast.AsyncWith)):
                for item in child.items:
                    if item.optional_vars is not None:
                        bind_target(item.optional_vars)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                names.add(child.name)
            elif isinstance(child, ast.NamedExpr):
                bind_target(child.target)
            if isinstance(child, (ast.Global, ast.Nonlocal)):
                names.update(child.names)
            visit(child)

    visit(tree)
    # 函数体里写了 global X 的，也算模块级绑定
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            names.update(node.names)
    return names


def _iter_code_objects(code: types.CodeType):
    """递归取出所有嵌套 code object（函数、方法、lambda、推导式）。"""
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield const
            yield from _iter_code_objects(const)


def _unresolved_globals(path: Path):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    rel = path.relative_to(BACKEND.parent).as_posix()
    allowed = set(ALLOWED_UNRESOLVED.get(rel, set()))
    known = _module_level_names(tree)
    module_code = compile(source, str(path), "exec")

    missing = []
    for code in _iter_code_objects(module_code):
        seen = set()
        for ins in dis.get_instructions(code):
            if ins.opname != "LOAD_GLOBAL":
                continue
            # 3.11+ 的 LOAD_GLOBAL 直接给 argval，不能用 lstrip 按字符集裁剪
            name = ins.argval
            if not isinstance(name, str) or name in seen:
                continue
            seen.add(name)
            if name in known or hasattr(builtins, name) or name in allowed:
                continue
            missing.append(f"{path.relative_to(BACKEND.parent)}:{code.co_firstlineno} "
                           f"{code.co_name}() -> {name}")
    return missing


@pytest.mark.parametrize(
    "path",
    sorted(p for p in BACKEND.rglob("*.py") if "__pycache__" not in p.parts),
    ids=lambda p: p.relative_to(BACKEND).as_posix(),
)
def test_no_unresolved_global_names(path):
    """每个模块的每个函数体里，引用的全局名都必须能解析。"""
    missing = _unresolved_globals(path)
    assert not missing, "发现未解析的全局名（运行到该分支会 NameError）:\n" + "\n".join(missing)
