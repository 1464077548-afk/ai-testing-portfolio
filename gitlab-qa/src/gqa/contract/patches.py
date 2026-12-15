"""官方 OpenAPI 的窄补丁：修文档自身的错误，不放宽接口校验。

背景
----
GitLab 的 `openapi_v2.yaml` 由 rake 自动生成，没把「可空字段」标成联合类型。
实测 19.0.1 的 GET /projects 会返回 `"description": null` 等值，而官方把
这些字段声明成单一 `string` / `integer`。这是**文档缺陷**，不是接口违约。

为什么不用豁免基线
------------------
豁免基线只把错误「归类」成文档缺口，schema 本身仍然是错的：换个人看报告
还是会发现校验不过，而且任何新增字段一旦命中宽口径规则就被悄悄放过。
这里改成在契约入库前修 schema，并让修复本身受版本锁保护：

* `docs/openapi-upstream.json` —— 官方原文，只读，哈希进锁；
* `docs/openapi-patches.json` —— 人工评审过的补丁，哈希进锁；
* `docs/gitlab-openapi.json` —— 由前两者确定性生成，运行时只用它。

CI 每次重新计算「原文 + 补丁」并与运行时文件比对，任何一边被偷改都会红。
补丁只接受 `replace_type` 一种操作，且必须给出改动前的精确值——
目标字段不存在或类型被别人改过都会直接失败，绝不会静默跳过。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any


class PatchError(RuntimeError):
    """补丁文件与目标规范不匹配。"""


def _root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return here.parents[3]


UPSTREAM_PATH = _root() / "docs" / "openapi-upstream.json"
PATCHES_PATH = _root() / "docs" / "openapi-patches.json"


def canonical_json(spec: Any) -> bytes:
    """与 tools/contract_lock.py --fetch 落盘方式一致的确定性序列化。"""
    return json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _resolve_parent(spec: dict, pointer: str) -> tuple[dict, str]:
    if not pointer.startswith("/"):
        raise PatchError(f"补丁路径必须是 JSON Pointer：{pointer!r}")
    parts = pointer[1:].split("/")
    if not parts or any(not p for p in parts):
        raise PatchError(f"补丁路径为空：{pointer!r}")
    node: Any = spec
    for part in parts[:-1]:
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            raise PatchError(f"补丁路径不存在：{pointer}（卡在 {key!r}）")
        node = node[key]
    if not isinstance(node, dict):
        raise PatchError(f"补丁路径的父节点不是对象：{pointer}")
    return node, parts[-1].replace("~1", "/").replace("~0", "~")


def apply_patches(spec: dict, doc: dict) -> dict:
    """把评审过的补丁应用到官方原文，返回新对象（不改入参）。

    只认 `replace_type`：必须同时给出 `from`（改动前的精确值）与 `to`。
    这样上游一旦修了文档、或有人先改过目标字段，补丁会立刻失败，
    逼人重新评审，而不是在已经正确的 schema 上再叠一次重复修改。
    """
    if doc.get("schema_version") != 1:
        raise PatchError(f"不支持的补丁 schema_version：{doc.get('schema_version')!r}")
    patched = copy.deepcopy(spec)
    count = 0
    for group in doc.get("patches", []):
        if not isinstance(group, dict):
            raise PatchError("补丁分组必须是对象")
        gid = group.get("id", "(unnamed)")
        ops = group.get("operations", [])
        if not isinstance(ops, list) or not ops:
            raise PatchError(f"补丁 {gid} 没有 operations")
        for op in ops:
            if not isinstance(op, dict) or op.get("op") != "replace_type":
                raise PatchError(f"补丁 {gid} 含不支持的操作：{op!r}")
            pointer = op.get("path")
            if "from" not in op or "to" not in op:
                raise PatchError(f"补丁 {gid} 的 replace_type 必须带 from 与 to")
            parent, key = _resolve_parent(patched, str(pointer))
            if key not in parent:
                raise PatchError(f"补丁 {gid} 的目标字段不存在：{pointer}")
            if parent[key] != op["from"]:
                raise PatchError(
                    f"补丁 {gid} 的目标值已变化：{pointer} 期望 {op['from']!r}，"
                    f"实际 {parent[key]!r}（上游可能已修复文档，请重新评审）"
                )
            parent[key] = copy.deepcopy(op["to"])
            count += 1
    if count == 0:
        raise PatchError("补丁文件里没有任何操作，拒绝生成空补丁的契约")
    return patched


def load_patches() -> tuple[dict, dict]:
    """读原文与补丁文件，缺文件或坏 JSON 都响，不退化成「无补丁」。"""
    for path in (UPSTREAM_PATH, PATCHES_PATH):
        if not path.is_file():
            raise PatchError(f"缺少文件：{path}")
    try:
        upstream = json.loads(UPSTREAM_PATH.read_text(encoding="utf-8"))
        doc = json.loads(PATCHES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PatchError(f"原文或补丁不可解析：{exc}") from exc
    return upstream, doc
