"""接口测试规范门禁：用代码守住「企业级接口测试」的硬约束。

为什么规范要写成测试，而不是写在文档里靠人自觉：

- 文档会被跳过，红灯不会。新加一条用例忘了 docstring、忘了 allure 元数据、
  忘了 `requires_token`，在这里立刻失败，而不是等复盘时才发现报告缺一页。
- 这一层不连 GitLab，跑一次不到 1 秒，所以放在 unit job 里、每次提交都跑。
- 每一条检查都对应一个真实踩过的坑，失败消息里写明了「为什么」和「怎么改」。

被检查的约束（与 `docs/api-test-design.md` 第 4 节一一对应）：
1. 目录即分层：测试文件必须落在 auth/functional/contract/reliability/data/platform；
2. 每个模块有设计说明（≥ 60 字）+ api/regression/分层三个 marker；
3. 每条用例有 docstring、allure epic/feature/story/severity、合法命名、不重名；
4. 不直接 import requests / jsonschema，不硬编码本机地址；
5. 不滥用 time.sleep，例外必须登记在 ALLOWED_SLEEP 并写明原因；
6. skip/fail 必须带原因；
7. 用到 Token 类夹具的用例必须打 requires_token，缺 Token 时 skip 而不是 401。
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
API_DIR = ROOT / "tests" / "api"
PYPROJECT = ROOT / "pyproject.toml"

#: 目录 → 分层 marker。新增一层必须同时改这里和 pyproject.toml。
LAYERS = {
    "auth": "auth",
    "functional": "functional",
    "contract": "contract",
    "reliability": "reliability",
    "data": "data",
    "platform": "platform",
}

#: 允许 sleep 的文件及原因。没有理由的 sleep 是假失败与慢用例的主要来源。
ALLOWED_SLEEP = {
    "tests/api/auth/test_auth_state_machine.py":
        "等服务端把令牌状态落库后再探测（OAuth 状态机的一致性窗口）",
    "tests/api/reliability/test_state_transitions.py":
        "等状态机异步落库后再读回（轮询在 gqa.utils.wait，此处为一次性等待）",
}

#: 需要 Token 的夹具：用到它们却没有 requires_token，缺 Token 时会得到 401 而不是 skip
TOKEN_FIXTURES = {
    "gl", "data_factory", "a_project", "an_open_issue", "member_client",
    "token_factory", "web_session", "oauth_flow", "oauth_app", "oauth_token",
}

#: pytest 内建 marker，不需要注册
BUILTIN_MARKS = {
    "parametrize", "skip", "skipif", "xfail", "usefixtures",
    "filterwarnings", "tryfirst", "trylast",
}

NAME_RE = re.compile(r"^test_[a-z0-9_]+$")
LOCAL_URL_RE = re.compile(r"https?://(localhost|127\.0\.0\.1)")


# ---------------------------------------------------------------- 解析
def api_modules() -> list[tuple[Path, ast.Module, str]]:
    out = []
    for path in sorted(API_DIR.rglob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        out.append((path, ast.parse(source), source))
    return out


def api_conftest() -> tuple[Path, ast.Module, str]:
    path = API_DIR / "conftest.py"
    source = path.read_text(encoding="utf-8")
    return path, ast.parse(source), source


def marks_in(node: ast.AST | list[ast.AST]) -> set[str]:
    text = ("\n".join(ast.unparse(n) for n in node)
            if isinstance(node, list) else ast.unparse(node))
    return set(re.findall(r"pytest\.mark\.([a-z0-9_]+)", text))


def module_marks(tree: ast.Module) -> set[str]:
    marks: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark"
                   for t in node.targets):
            continue
        marks |= marks_in(node.value)
    return marks


def registered_markers() -> set[str]:
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    raw = config["tool"]["pytest"]["ini_options"]["markers"]
    names = set()
    for item in raw:
        name = item.split(":", 1)[0].strip()
        name = name.split("(", 1)[0].strip()
        names.add(name)
    return names


def iter_test_functions(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name.startswith("test_"):
            yield node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and sub.name.startswith("test_"):
                    yield sub


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _calls(node: ast.AST, qualname: str) -> list[ast.Call]:
    return [n for n in ast.walk(node)
            if isinstance(n, ast.Call) and ast.unparse(n.func) == qualname]


# ---------------------------------------------------------------- 1. 分层
def test_api_tests_live_in_layer_packages():
    """目录必须表达分层；平铺在 tests/api 根下的用例一律不认。"""
    stray = [rel(p) for p, _, _ in api_modules() if p.parent == API_DIR]
    layers = {p.parent.name for p, _, _ in api_modules()}
    unknown = layers - set(LAYERS)
    assert not stray, (
        "以下用例没有落在分层目录里，无法被分层 marker 调度：\n"
        + "\n".join(stray)
        + f"\n可用的层：{sorted(LAYERS)}"
    )
    assert not unknown, (
        f"出现未登记的分层目录：{sorted(unknown)}；"
        "新增层必须同时更新 LAYERS 与 pyproject.toml 的 markers"
    )
    # 每一层至少有 1 个模块，避免留下空目录后误以为那一层还有覆盖
    for name in LAYERS:
        assert (API_DIR / name).is_dir(), f"分层目录缺失：tests/api/{name}"


# ---------------------------------------------------------------- 2. 模块
def test_every_module_has_design_note_and_layer_marker():
    """模块 docstring 写「测什么、为什么这样测」，pytestmark 标清分层。"""
    violations: list[str] = []
    registered = registered_markers()
    for path, tree, _ in api_modules():
        doc = ast.get_docstring(tree) or ""
        if len(doc.strip()) < 60:
            violations.append(
                f"{rel(path)}：模块 docstring 只有 {len(doc.strip())} 字，"
                "至少 60 字，写清本组用例守什么、期望值从哪来")
        marks = module_marks(tree)
        layer = LAYERS.get(path.parent.name)
        for required in ("api", "regression", layer):
            if required and required not in marks:
                violations.append(f"{rel(path)}：pytestmark 缺少 {required}")
        unknown = marks - registered - BUILTIN_MARKS
        if unknown:
            violations.append(
                f"{rel(path)}：使用了未注册 marker {sorted(unknown)}，"
                "先加到 pyproject.toml 再使用（--strict-markers 会直接报错）")
    assert not violations, "\n".join(violations)


# ---------------------------------------------------------------- 3. 用例
def test_every_case_has_metadata_and_intent():
    """每条用例都要能回答：测什么（docstring）/ 归到哪个业务特性（allure）。"""
    violations: list[str] = []
    for path, tree, _ in api_modules():
        names: dict[str, int] = {}
        for node in iter_test_functions(tree):
            names[node.name] = names.get(node.name, 0) + 1
            doc = ast.get_docstring(node) or ""
            if len(doc.strip()) < 8:
                violations.append(
                    f"{rel(path)}::{node.name}：缺少 docstring（写「守什么/为什么」，"
                    "它会进用例清单的「设计说明」列）")
            decorators = ast.unparse(node.decorator_list)
            for kind in ("epic", "feature", "story", "severity"):
                if f"allure.{kind}" not in decorators:
                    violations.append(
                        f"{rel(path)}::{node.name}：缺少 allure.{kind} 装饰器")
            if not NAME_RE.fullmatch(node.name):
                violations.append(
                    f"{rel(path)}::{node.name}：命名应为 test_ + 小写字母/数字/下划线")
        duplicated = sorted(name for name, count in names.items() if count > 1)
        if duplicated:
            violations.append(
                f"{rel(path)}：同名用例 {duplicated} 会互相覆盖，pytest 只收集最后一个")
    assert not violations, "\n".join(violations)


# ---------------------------------------------------------------- 4. 依赖
def test_no_direct_http_or_schema_dependency():
    """用例只通过框架客户端说话。

    直接 import requests 会绕过重试、限流、日志、契约覆盖率埋点；
    直接 import jsonschema 会绕开官方 OpenAPI 契约层，等于又造了一套 schema。
    """
    violations: list[str] = []
    for path, tree, _ in api_modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in {"requests", "jsonschema"}:
                        violations.append(f"{rel(path)}:{node.lineno} 直接 import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in {"requests", "jsonschema"}:
                    violations.append(f"{rel(path)}:{node.lineno} 直接 import {node.module}")
            elif isinstance(node, ast.Attribute) and ast.unparse(node).startswith("requests."):
                violations.append(f"{rel(path)}:{node.lineno} 直接调用 requests.*")
    assert not violations, "\n".join(violations)


def test_no_hardcoded_local_target():
    """测试目标地址只能来自 settings；硬编码 localhost 会让 CI 打到错误实例。"""
    violations: list[str] = []
    for path, tree, source in api_modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and LOCAL_URL_RE.search(node.value):
                violations.append(f"{rel(path)}:{node.lineno} 硬编码本机地址 {node.value!r}")
    assert not violations, "\n".join(violations)


# ---------------------------------------------------------------- 5. 时间
def test_sleep_is_registered_with_reason():
    """time.sleep 必须登记原因；能轮询就别睡，睡了就要说明等什么。"""
    violations: list[str] = []
    for path, tree, _ in api_modules():
        sleeps = _calls(tree, "time.sleep")
        if sleeps and rel(path) not in ALLOWED_SLEEP:
            violations.append(
                f"{rel(path)}:{sleeps[0].lineno} 使用了 time.sleep；"
                "改用 gqa.utils.wait.wait_until 轮询，或在 ALLOWED_SLEEP 登记原因")
    assert not violations, "\n".join(violations)


# ---------------------------------------------------------------- 6. 跳过
def test_skip_and_fail_carry_a_reason():
    """skip/fail 不写原因，报告上就只剩「没跑」，没人知道该去修什么。"""
    violations: list[str] = []
    for path, tree, _ in api_modules() + [api_conftest()]:
        for qualname in ("pytest.skip", "pytest.fail"):
            for call in _calls(tree, qualname):
                reason = call.args or [k.value for k in call.keywords if k.arg == "reason"]
                if not reason:
                    violations.append(f"{rel(path)}:{call.lineno} {qualname}() 没有原因")
    assert not violations, "\n".join(violations)


# ---------------------------------------------------------------- 7. Token
def test_token_cases_are_marked_requires_token():
    """用到会把数据写到实例上的夹具，必须打 requires_token。

    否则普通开发者本地没配 Token 时，用例收到的是 401，
    被当成「产品缺陷」排查半天；正确行为是整条 skip 并说明缺什么。
    """
    violations: list[str] = []
    for path, tree, _ in api_modules():
        mod_marks = module_marks(tree)
        for node in iter_test_functions(tree):
            fixtures = {a.arg for a in node.args.args}
            used = fixtures & TOKEN_FIXTURES
            if not used:
                continue
            marks = mod_marks | marks_in(node.decorator_list)
            if "requires_token" not in marks:
                violations.append(
                    f"{rel(path)}::{node.name} 用了 {sorted(used)}，"
                    "但模块和用例都没有 requires_token")
    assert not violations, "\n".join(violations)
