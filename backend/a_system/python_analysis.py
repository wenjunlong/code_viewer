from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class SourceSpan:
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    start_byte: int
    end_byte: int


@dataclass(frozen=True, slots=True)
class PythonCall:
    qualified_name: str
    name: str
    argument_names: tuple[str, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PythonOrmUsage:
    model_name: str
    access_kind: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PythonSql:
    raw_text: str
    span: SourceSpan


@dataclass(slots=True)
class PythonDeclaration:
    kind: str
    name: str
    qualified_name: str
    signature: str | None
    span: SourceSpan
    decorators: list[str] = field(default_factory=list)
    route: dict[str, Any] | None = None
    calls: list[PythonCall] = field(default_factory=list)
    orm_usages: list[PythonOrmUsage] = field(default_factory=list)
    sql: list[PythonSql] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PythonModel:
    name: str
    qualified_name: str
    table: str
    schema: str | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PythonAnalysis:
    status: str
    declarations: list[PythonDeclaration]
    models: list[PythonModel]
    limitation: str | None = None


class _Offsets:
    def __init__(self, source: str) -> None:
        lines = source.splitlines(keepends=True)
        self._starts: list[int] = []
        offset = 0
        for line in lines:
            self._starts.append(offset)
            offset += len(line.encode("utf-8"))
        if not self._starts:
            self._starts.append(0)

    def span(self, node: ast.AST) -> SourceSpan:
        start_line = int(getattr(node, "lineno", 1))
        end_line = int(getattr(node, "end_lineno", start_line))
        start_col = int(getattr(node, "col_offset", 0))
        end_col = int(getattr(node, "end_col_offset", start_col))
        return SourceSpan(
            start_line=start_line,
            start_col=start_col + 1,
            end_line=end_line,
            end_col=end_col + 1,
            start_byte=self._starts[start_line - 1] + start_col,
            end_byte=self._starts[end_line - 1] + end_col,
        )


def _dotted(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    return ""


def _literal_string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _literal_strings(node: ast.AST | None) -> list[str]:
    value = _literal_string(node)
    if value is not None:
        return [value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [item for child in node.elts if (item := _literal_string(child)) is not None]
    return []


def _route(
    decorators: list[ast.expr], routers: dict[str, str]
) -> dict[str, Any] | None:
    methods = {
        "get": "GET",
        "post": "POST",
        "put": "PUT",
        "delete": "DELETE",
        "patch": "PATCH",
        "options": "OPTIONS",
        "head": "HEAD",
    }
    for decorator in decorators:
        if not isinstance(decorator, ast.Call):
            continue
        dotted = _dotted(decorator.func)
        receiver = dotted.rsplit(".", 1)[0] if "." in dotted else ""
        if receiver not in routers:
            continue
        name = dotted.rsplit(".", 1)[-1]
        if name not in methods and name != "api_route":
            continue
        paths = _literal_strings(decorator.args[0]) if decorator.args else []
        if not paths:
            continue
        prefix = routers[receiver]
        paths = [f"/{prefix.strip('/')}/{path.strip('/')}".replace("//", "/") for path in paths]
        method = methods.get(name)
        if name == "api_route":
            method_node = next(
                (keyword.value for keyword in decorator.keywords if keyword.arg == "methods"),
                None,
            )
            declared_methods = _literal_strings(method_node)
            method = declared_methods[0].upper() if len(declared_methods) == 1 else None
        return {"method": method, "paths": paths, "declaration": ast.unparse(decorator)}
    return None


def _schema(node: ast.ClassDef) -> str | None:
    for statement in node.body:
        if not isinstance(statement, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "__table_args__"
            for target in statement.targets
        ):
            continue
        values = (
            statement.value.elts
            if isinstance(statement.value, ast.Tuple)
            else [statement.value]
        )
        for value in values:
            if not isinstance(value, ast.Dict):
                continue
            for key, item in zip(value.keys, value.values, strict=True):
                if _literal_string(key) == "schema":
                    return _literal_string(item)
    return None


def _model(
    node: ast.ClassDef,
    module_name: str,
    offsets: _Offsets,
    *,
    declarative: bool,
) -> PythonModel | None:
    if not declarative:
        return None
    table = None
    for statement in node.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if any(isinstance(target, ast.Name) and target.id == "__tablename__" for target in targets):
            table = _literal_string(statement.value)
            break
    if table is None:
        return None
    return PythonModel(
        name=node.name,
        qualified_name=f"{module_name}.{node.name}" if module_name else node.name,
        table=table,
        schema=_schema(node),
        span=offsets.span(node),
    )


class _BodyVisitor(ast.NodeVisitor):
    def __init__(
        self,
        offsets: _Offsets,
        *,
        core_functions: dict[str, str],
        session_names: set[str],
        text_functions: set[str],
    ) -> None:
        self.offsets = offsets
        self.core_functions = core_functions
        self.session_names = session_names
        self.text_functions = text_functions
        self.calls: list[PythonCall] = []
        self.orm_usages: list[PythonOrmUsage] = []
        self.sql: list[PythonSql] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return

    def visit_Call(self, node: ast.Call) -> None:
        qualified = _dotted(node.func)
        if qualified:
            argument_names = tuple(
                name for argument in node.args if (name := _dotted(argument))
            )
            call = PythonCall(
                qualified_name=qualified,
                name=qualified.rsplit(".", 1)[-1],
                argument_names=argument_names,
                span=self.offsets.span(node),
            )
            self.calls.append(call)
            if qualified in self.text_functions and node.args:
                raw_text = _literal_string(node.args[0])
                if raw_text is not None:
                    self.sql.append(PythonSql(raw_text, self.offsets.span(node.args[0])))
            access_kind = self.core_functions.get(qualified)
            if access_kind is None and "." in qualified:
                receiver, method = qualified.rsplit(".", 1)
                if receiver in self.session_names and method in {"query"}:
                    access_kind = "read"
                elif receiver in self.session_names and method in {
                    "add",
                    "add_all",
                    "merge",
                    "delete",
                }:
                    access_kind = "write"
            if access_kind is not None:
                for model_name in argument_names:
                    self.orm_usages.append(
                        PythonOrmUsage(model_name.rsplit(".", 1)[-1], access_kind, call.span)
                    )
        self.generic_visit(node)


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    names = [argument.arg for argument in arguments]
    if node.args.vararg is not None:
        names.append(f"*{node.args.vararg.arg}")
    if node.args.kwarg is not None:
        names.append(f"**{node.args.kwarg.arg}")
    return f"{node.name}({','.join(names)})"


def analyze_python(source: bytes, *, module_name: str) -> PythonAnalysis:
    try:
        decoded = source.decode("utf-8")
    except UnicodeDecodeError:
        return PythonAnalysis("failed", [], [], "Python source is not valid UTF-8.")
    try:
        tree = ast.parse(decoded)
    except SyntaxError as exc:
        return PythonAnalysis(
            "failed",
            [],
            [],
            f"Python AST parse failed at line {exc.lineno or 0}; no declarations were retained.",
        )
    offsets = _Offsets(decoded)
    imported: dict[tuple[str, str], str] = {}
    module_aliases: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.module:
            for alias in statement.names:
                imported[(statement.module, alias.name)] = alias.asname or alias.name
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                module_aliases[alias.name] = alias.asname or alias.name

    shadowed_names: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            shadowed_names.add(statement.name)
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    shadowed_names.add(target.id)

    fastapi_constructors = {
        alias
        for (module, name), alias in imported.items()
        if module == "fastapi" and name in {"FastAPI", "APIRouter"}
        and alias not in shadowed_names
    }
    fastapi_modules = {
        alias
        for module, alias in module_aliases.items()
        if module == "fastapi" and alias not in shadowed_names
    }
    routers: dict[str, str] = {}
    for statement in tree.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        valid_constructor = False
        prefix = ""
        if isinstance(statement.value, ast.Call):
            constructor = _dotted(statement.value.func)
            valid_constructor = constructor in fastapi_constructors or any(
                constructor in {f"{module}.FastAPI", f"{module}.APIRouter"}
                for module in fastapi_modules
            )
            prefix_node = next(
                (keyword.value for keyword in statement.value.keywords if keyword.arg == "prefix"),
                None,
            )
            prefix = _literal_string(prefix_node) or ""
        for target in targets:
            if isinstance(target, ast.Name):
                if valid_constructor:
                    routers[target.id] = prefix
                else:
                    routers.pop(target.id, None)

    sqlalchemy_modules = {
        alias
        for module, alias in module_aliases.items()
        if module == "sqlalchemy" and alias not in shadowed_names
    }
    sqlalchemy_orm_modules = {
        alias
        for module, alias in module_aliases.items()
        if module == "sqlalchemy.orm" and alias not in shadowed_names
    }
    core_functions = {
        alias: "read" if name == "select" else "write"
        for (module, name), alias in imported.items()
        if module == "sqlalchemy" and name in {"select", "insert", "update", "delete"}
        and alias not in shadowed_names
    }
    for module in sqlalchemy_modules:
        core_functions.update(
            {
                f"{module}.{name}": "read" if name == "select" else "write"
                for name in ("select", "insert", "update", "delete")
            }
        )
    text_functions = {
        alias
        for (module, name), alias in imported.items()
        if module == "sqlalchemy" and name == "text"
        and alias not in shadowed_names
    }
    text_functions.update(f"{module}.text" for module in sqlalchemy_modules)
    declarative_constructors = {
        alias
        for (module, name), alias in imported.items()
        if module == "sqlalchemy.orm" and name == "DeclarativeBase"
        and alias not in shadowed_names
    }
    if sqlalchemy_orm_modules:
        declarative_constructors.add("DeclarativeBase")
    session_types = {
        alias
        for (module, name), alias in imported.items()
        if module == "sqlalchemy.orm" and name == "Session" and alias not in shadowed_names
    }
    session_types.update(f"{module}.Session" for module in sqlalchemy_orm_modules)
    declarative_bases: set[str] = set()
    declarative_models: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.ClassDef):
            continue
        bases = {_dotted(base).rsplit(".", 1)[-1] for base in statement.bases}
        if bases & declarative_constructors:
            declarative_bases.add(statement.name)
        elif bases & declarative_bases:
            declarative_models.add(statement.name)

    dynamic_constructs = any(
        isinstance(node, ast.Call)
        and (
            _dotted(node.func).rsplit(".", 1)[-1]
            in {"getattr", "setattr", "__import__", "import_module"}
            or (
                _dotted(node.func) in text_functions
                and (not node.args or _literal_string(node.args[0]) is None)
            )
            or (
                _dotted(node.func).rsplit(".", 1)[-1]
                in {"get", "post", "put", "delete", "patch", "api_route"}
                and _dotted(node.func).rsplit(".", 1)[0] in routers
                and (not node.args or not _literal_strings(node.args[0]))
            )
        )
        for node in ast.walk(tree)
    )
    dynamic_constructs = dynamic_constructs or any(
        isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(target, ast.Name) and target.id == "__tablename__"
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
        and _literal_string(node.value) is None
        for node in ast.walk(tree)
    )
    declarations: list[PythonDeclaration] = []
    models: list[PythonModel] = []

    def visit(nodes: list[ast.stmt], owners: list[str]) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                qualified = ".".join([part for part in [module_name, *owners, node.name] if part])
                decorators = [ast.unparse(item) for item in node.decorator_list]
                declarations.append(
                    PythonDeclaration(
                        "class", node.name, qualified, None, offsets.span(node), decorators
                    )
                )
                model = _model(
                    node,
                    ".".join([module_name, *owners]),
                    offsets,
                    declarative=not owners and node.name in declarative_models,
                )
                if model is not None:
                    models.append(model)
                visit(node.body, [*owners, node.name])
                continue
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            signature = _signature(node)
            owner = ".".join([part for part in [module_name, *owners] if part])
            qualified = f"{owner}#{signature}" if owner else signature
            session_names = {
                argument.arg
                for argument in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
                if _dotted(argument.annotation) in session_types
            }
            body = _BodyVisitor(
                offsets,
                core_functions=core_functions,
                session_names=session_names,
                text_functions=text_functions,
            )
            for statement in node.body:
                body.visit(statement)
            decorators = [ast.unparse(item) for item in node.decorator_list]
            declarations.append(
                PythonDeclaration(
                    "method" if owners else "function",
                    node.name,
                    qualified,
                    signature,
                    offsets.span(node),
                    decorators,
                    _route(node.decorator_list, routers),
                    body.calls,
                    body.orm_usages,
                    body.sql,
                )
            )

    visit(tree.body, [])
    limitation = (
        "Python dynamic getattr or SQL expression was not resolved; runtime imports, dynamic "
        "table names, monkey patches, and non-literal SQL remain unsupported."
        if dynamic_constructs
        else None
    )
    return PythonAnalysis("complete", declarations, models, limitation)
