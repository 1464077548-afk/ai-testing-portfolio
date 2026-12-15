"""官方 OpenAPI 契约：加载、版本锁、路由匹配、响应 Schema 提取。

这是本框架**唯一**的 Schema 来源：读的是**服务端官方承诺**
（`docs/gitlab-openapi.json`，锁定 v19.0.1-ee），不是我方手写的期望。
以前那套手写 JSON Schema（`gqa/contracts.py`）已删除——两套描述来源
并存时，它们迟早会互相矛盾，而矛盾的那一次一定是手写的那套在骗人。

Swagger 2.0 与 OAS3 的三个差异在实现里都处理了：
1. 响应 schema 在 `responses[code].schema`，没有 `content[application/json]`；
2. `$ref` 指向 `#/definitions/X`（682 个 definition），不是 `#/components/schemas/X`；
3. 规范基于 JSON Schema Draft 4，所以用 `Draft4Validator`，不用默认的 2020-12。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .patches import (  # 官方原文的窄补丁；不在这里放宽任何接口校验
    PatchError,
    apply_patches,
    canonical_json,
)

METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
DRAFT4 = "http://json-schema.org/draft-04/schema#"


def _find_root() -> Path:
    """向上找 pyproject.toml，避免把项目根写死在 parents[N] 里。

    parents[3] 在 `src/gqa/contract/spec.py` 下恰好是根，但只要目录
    层级动一下就会静默指错位置——契约文件读不到时报错还算好，
    更糟的是读到别处同名文件，校验全过却根本不是这份契约。
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return here.parents[3]


ROOT = _find_root()
SPEC_PATH = ROOT / "docs" / "gitlab-openapi.json"
LOCK_PATH = ROOT / "docs" / "openapi.lock.json"
SOURCE_YAML = ROOT / "docs" / "openapi_v2_19.0.1.yaml"

# 官方源：文件名里的 v2 是 Swagger 2.0，不是 API 版本。
SOURCE_URL_TMPL = (
    "https://gitlab.com/api/v4/projects/gitlab-org%2Fgitlab/"
    "repository/files/doc%2Fapi%2Fopenapi%2Fopenapi_v2.yaml/raw?ref={ref}"
)


# ---------------------------------------------------------------------------
# 版本锁
# ---------------------------------------------------------------------------
def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_lock() -> dict:
    """读锁文件。缺文件必须响，不能退化成「没锁也照跑」。"""
    if not LOCK_PATH.is_file():
        raise FileNotFoundError(
            f"缺少契约版本锁：{LOCK_PATH}。请执行 "
            "python tools/contract_lock.py --fetch --version 19.0.1"
        )
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


def _stats(spec: dict) -> dict:
    """可复算的规范指纹。

    只比 sha256 不够：有人把 JSON 格式化一下（内容等价）也会红，
    但真正的风险是「悄悄换一版规范」。所以指纹里同时锁住
    路径数 / 操作数 / definition 数 / 可契约校验操作数——
    这些数变了，说明契约范围变了，必须人工确认。
    """
    paths = spec.get("paths", {}) or {}
    operations = 0
    contractable = 0
    for item in paths.values():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if method.lower() not in METHODS or not isinstance(op, dict):
                continue
            operations += 1
            responses = op.get("responses", {}) or {}
            if any(
                isinstance(r, dict) and r.get("schema") and str(code).startswith("2")
                for code, r in responses.items()
            ):
                contractable += 1
    return {
        "path_count": len(paths),
        "operation_count": operations,
        "definition_count": len(spec.get("definitions", {}) or {}),
        "contractable_operations": contractable,
        "api_version": (spec.get("info") or {}).get("version", ""),
        "swagger": str(spec.get("swagger", "")),
    }


def _rel(path: Path) -> str:
    """相对项目根的路径。临时目录（自检）下不在根内时退化为文件名。"""
    try:
        return str(path.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return path.name


def _resolve_doc(rel: str) -> Path:
    """锁里的相对路径既可能是根目录相对，也可能是 docs 相对（临时目录自检）。"""
    direct = ROOT / rel
    if direct.is_file():
        return direct
    return ROOT / "docs" / rel


def build_lock(
    spec: dict,
    *,
    gitlab_version: str,
    source_ref: str,
    json_path: Path = SPEC_PATH,
    yaml_path: Path | None = SOURCE_YAML,
    # 默认 None：临时目录里的自检不该意外锁到仓库的补丁文件。
    # 正式的 --fetch 会显式传入这三个路径。
    upstream_path: Path | None = None,
    patches_path: Path | None = None,
) -> dict:
    """由规范内容生成锁文件（供 tools/contract_lock.py 落盘）。

    锁三层哈希：官方原文（upstream）+ 已评审补丁（patches）+ 运行时契约（spec）。
    只锁运行时文件挡不住「有人把补丁扩大后重新生成契约」——
    那看起来是一次普通的契约更新，实际是把校验放宽了。
    """
    lock = {
        "spec_file": _rel(json_path),
        "source_url": SOURCE_URL_TMPL.format(ref=source_ref),
        "source_ref": source_ref,
        # info.version 是 "v4"（API 版本），不是 GitLab 版本号。
        # 版本绑定只能靠锁文件里的这个字段，别指望从规范内部读出来。
        "gitlab_version": gitlab_version,
        "sha256": _sha256(json_path),
        **_stats(spec),
    }
    if yaml_path is not None and yaml_path.is_file():
        lock["source_yaml"] = _rel(yaml_path)
        lock["source_yaml_sha256"] = _sha256(yaml_path)
    if upstream_path is not None and upstream_path.is_file():
        lock["upstream_file"] = _rel(upstream_path)
        lock["upstream_sha256"] = _sha256(upstream_path)
    if patches_path is not None and patches_path.is_file():
        try:
            doc = json.loads(patches_path.read_text(encoding="utf-8"))
            count = sum(
                len(g.get("operations", []))
                for g in doc.get("patches", [])
                if isinstance(g, dict)
            )
        except (OSError, ValueError) as exc:
            raise ValueError(f"补丁文件不可解析：{patches_path}：{exc}") from exc
        lock["patches_file"] = _rel(patches_path)
        lock["patches_sha256"] = _sha256(patches_path)
        lock["patch_count"] = count
    return lock


def verify_lock(*, expect_version: str | None = None) -> list[str]:
    """校验契约文件没被偷偷改动。返回问题列表，空列表 = 通过。

    CI 在跑任何测试之前调用它。文件哈希、规范指纹、绑定版本三者
    任一对不上都返回非零问题——「契约变了但没人评审」正是要防的事。
    """
    problems: list[str] = []
    try:
        lock = load_lock()
    except (OSError, ValueError) as exc:
        return [f"锁文件不可读：{exc}"]

    if expect_version and lock.get("gitlab_version") != expect_version:
        problems.append(
            f"绑定版本不符：锁文件 {lock.get('gitlab_version')!r}，期望 {expect_version!r}"
        )

    if not SPEC_PATH.is_file():
        return problems + [f"契约文件不存在：{SPEC_PATH}"]
    if _sha256(SPEC_PATH) != lock.get("sha256"):
        problems.append("gitlab-openapi.json 的 sha256 与锁文件不一致——契约文件被改过")

    try:
        spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return problems + [f"契约文件不是合法 JSON：{exc}"]

    actual = _stats(spec)
    for key, expected in lock.items():
        if key in actual and actual[key] != expected:
            problems.append(f"{key} 不符：锁文件 {expected!r}，实际 {actual[key]!r}")

    yaml_rel = lock.get("source_yaml")
    if yaml_rel:
        yp = _resolve_doc(yaml_rel)
        if yp.is_file() and _sha256(yp) != lock.get("source_yaml_sha256"):
            problems.append(f"源 YAML 被改动：{yaml_rel}")

    # 契约必须能从「官方原文 + 已评审补丁」确定性重算出来。
    # 只锁运行时文件不够：有人把补丁扩大后重新生成契约，看着像正常更新，
    # 实际是把校验悄悄放宽了。三层哈希缺一不可。
    upstream_rel = lock.get("upstream_file")
    patches_rel = lock.get("patches_file")
    upstream_path = _resolve_doc(upstream_rel) if upstream_rel else None
    patches_path = _resolve_doc(patches_rel) if patches_rel else None
    if upstream_path is not None:
        if not upstream_path.is_file():
            problems.append(f"缺少官方原文：{upstream_rel}")
        elif _sha256(upstream_path) != lock.get("upstream_sha256"):
            problems.append("openapi-upstream.json 被改动——官方原文不允许静默替换")
    if patches_path is not None:
        if not patches_path.is_file():
            problems.append(f"缺少补丁文件：{patches_rel}")
        elif _sha256(patches_path) != lock.get("patches_sha256"):
            problems.append("openapi-patches.json 被改动（补丁范围变化必须评审）")
    if (upstream_path is not None and patches_path is not None
            and upstream_path.is_file() and patches_path.is_file()):
        try:
            upstream = json.loads(upstream_path.read_text(encoding="utf-8"))
            doc = json.loads(patches_path.read_text(encoding="utf-8"))
            if doc.get("spec_gitlab_version") != lock.get("gitlab_version"):
                problems.append("补丁绑定的 GitLab 版本与锁文件不符")
            if doc.get("upstream_sha256") != lock.get("upstream_sha256"):
                problems.append("补丁绑定的 upstream_sha256 与锁文件不符")
            rebuilt = apply_patches(upstream, doc)
            if canonical_json(rebuilt) != canonical_json(spec):
                problems.append(
                    "gitlab-openapi.json 与「官方原文 + 已评审补丁」重算结果不一致——"
                    "运行时契约不是可复现生成的"
                )
        except (OSError, ValueError, PatchError) as exc:
            problems.append(f"补丁不可应用：{exc}")
    return problems


# ---------------------------------------------------------------------------
# 路由匹配
# ---------------------------------------------------------------------------
def normalize_request_path(path: str) -> str:
    """把实际请求路径归一成可与 OpenAPI 模板比对的形态。

    客户端里传的是 `/projects/12/issues/3`，完整 URL 里是
    `http://host/api/v4/projects/12/issues/3`，OpenAPI 里是
    `/api/v4/projects/{id}/issues/{issue_iid}`。三种形态都要收敛到同一尺度。

    URL 编码段（%2F、%2E）**不解码**：解码会把 namespace/project
    和分支名撑成两级路径，反而匹配不上单段占位符。
    """
    if "://" in path:
        path = urlparse(path).path
    path = re.sub(r"^/api/v\d+", "", path)
    path = path.split("?")[0]
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or "/"


def _strip_prefix(template: str) -> str:
    return re.sub(r"^/api/v\d+", "", template) or "/"


def _template_regex(template: str) -> re.Pattern[str]:
    """OpenAPI 路径模板 → 正则。占位符名（{id}/{issue_iid}/{sha}…）
    各不相同，统一按「非斜杠的一段」处理即可。"""
    out = ""
    for part in re.split(r"(\{[^}]+\})", template):
        out += r"[^/]+" if part.startswith("{") and part.endswith("}") else re.escape(part)
    return re.compile(f"^{out}$")


def _specificity(template: str) -> tuple[int, int]:
    """静态段数 / 静态字符数。排序时大的优先，避免 `/projects/{id}`
    抢走 `/projects/search` 这类更具体的路由。"""
    parts = re.split(r"\{[^}]+\}", template)
    return (len([p for p in parts if p.strip("/")]), sum(len(p) for p in parts))


@dataclass(frozen=True)
class OperationMatch:
    """一次 method + path 匹配的结果。"""

    method: str
    template: str       # 去掉 /api/v4 后的模板
    raw_path: str       # OpenAPI 里的原始路径
    operation: dict

    @property
    def key(self) -> str:
        """覆盖率报告里的端点标识。"""
        return f"{self.method} {self.raw_path}"

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(self.operation.get("tags", ()) or ())


class OpenAPISpec:
    """内存中的官方契约。加载一次，全进程复用。"""

    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.definitions: dict = doc.get("definitions", {}) or {}
        self.paths: dict = doc.get("paths", {}) or {}
        self.info: dict = doc.get("info", {}) or {}
        self._index: list[tuple[tuple[int, int], str, str, str, dict, re.Pattern[str]]] = []
        self._build_index()

    def _build_index(self) -> None:
        entries = []
        for raw_path, item in self.paths.items():
            if not isinstance(item, dict):
                continue
            for method, op in item.items():
                if method.lower() not in METHODS or not isinstance(op, dict):
                    continue
                tmpl = _strip_prefix(raw_path)
                entries.append((
                    _specificity(tmpl), method.upper(), tmpl, raw_path, op,
                    _template_regex(tmpl),
                ))
        # 更具体的模板排前面：静态段多 → 静态字符多 → 字典序稳定
        entries.sort(key=lambda e: (-e[0][0], -e[0][1], e[2]))
        self._index = entries

    # ---------------------------------------------------------------- 匹配
    def match(self, method: str, path: str) -> OperationMatch | None:
        norm = normalize_request_path(path)
        upper = method.upper()
        for _, m, tmpl, raw, op, regex in self._index:
            if m == upper and regex.match(norm):
                return OperationMatch(upper, tmpl, raw, op)
        return None

    # ---------------------------------------------------------------- Schema
    def response_schema(self, match: OperationMatch, status: int) -> dict | None:
        """取该状态码的响应 JSON Schema，并包装成可独立校验的自包含 schema。

        `$ref` 保留原样（`#/definitions/X`），把 definitions 挂到根上，
        Draft4Validator 就能就地解析——不需要把 682 个 definition 全内联，
        那样既慢又容易在自引用结构上无限展开。
        """
        responses = match.operation.get("responses", {}) or {}
        chosen: Any = None
        for code, resp in responses.items():
            if str(code) == str(status):
                chosen = resp
                break
        if chosen is None:
            chosen = responses.get("default")
        if not isinstance(chosen, dict):
            return None
        schema = chosen.get("schema")
        if not isinstance(schema, dict):
            return None
        wrapped = dict(schema)
        wrapped["definitions"] = {
            **self.definitions, **(schema.get("definitions") or {})
        }
        wrapped.setdefault("$schema", DRAFT4)
        return wrapped

    def has_response_schema(self, match: OperationMatch, status: int) -> bool:
        return self.response_schema(match, status) is not None

    # ---------------------------------------------------------------- 分母
    def contractable_operations(self) -> list[OperationMatch]:
        """覆盖率分母：官方定义了 2xx JSON 响应 schema 的操作。

        没有响应 schema 的操作根本无从做契约基准校验，把它们算进分母
        会让覆盖率永远到不了一个可达的天花板，度量就失去意义了。
        """
        out = []
        for _, m, tmpl, raw, op, _ in self._index:
            responses = op.get("responses", {}) or {}
            if any(
                isinstance(r, dict) and r.get("schema") and str(code).startswith("2")
                for code, r in responses.items()
            ):
                out.append(OperationMatch(m, tmpl, raw, op))
        return out

    @property
    def operation_count(self) -> int:
        return len(self._index)


# ---------------------------------------------------------------------------
# 单例
# ---------------------------------------------------------------------------
_SPEC: OpenAPISpec | None = None
_LOCK = threading.Lock()


def get_spec(path: Path | None = None) -> OpenAPISpec:
    """懒加载 + 进程内缓存。JSON 比原始 YAML 快一个数量级，
    这也是必须把规范落成 .json 而不是运行时解析 .yaml 的原因。"""
    global _SPEC
    if _SPEC is None:
        with _LOCK:
            if _SPEC is None:
                p = path or SPEC_PATH
                if not p.is_file():
                    raise FileNotFoundError(
                        f"找不到官方契约文件：{p}。"
                        "执行 python tools/contract_lock.py --fetch --version 19.0.1"
                    )
                _SPEC = OpenAPISpec(json.loads(p.read_text(encoding="utf-8")))
    return _SPEC


def reset_spec_cache() -> None:
    """仅供自检用例隔离用。"""
    global _SPEC
    with _LOCK:
        _SPEC = None
