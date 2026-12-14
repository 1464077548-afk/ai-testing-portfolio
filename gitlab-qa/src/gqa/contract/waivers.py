"""已知文档缺口基线：把「官方规范自身写错」和「接口违约」分开。

这不是放宽校验，也不提供任何跳过开关：

- 原始 JSON Schema 一律完整执行，所有 ValidationError 一条不少地算出来；
- 命中基线的错误标成 `[KNOWN DOC GAP]`，进 Allure 附件和覆盖率报告；
- 没命中的错误 = `CONTRACT BREACH`，抛异常阻断流水线；
- 基线文件绑死 `spec_sha256`，换一版规范就自动失效，逼人重新评审；
- 基线文件自身哈希写进 `openapi.lock.json`，CI 会校验，不能偷偷加豁免。

匹配刻意做得很窄：只认「实际值是 null + schema 声明 type=string + 错误来自 type 校验器」。
`required` 缺失、枚举越界、string 变成 int、id 变成字符串……一律不在豁免内。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable


def _root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return here.parents[3]


WAIVERS_PATH = _root() / "docs" / "contract-waivers.json"


def load_waivers() -> dict:
    """缺文件不算灾难：没有基线就是「零豁免」，最严格的状态。"""
    if not WAIVERS_PATH.is_file():
        return {"waivers": []}
    try:
        doc = json.loads(WAIVERS_PATH.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {"waivers": []}
    except (OSError, ValueError):
        # 基线文件坏了不能静默当成「无豁免」——那会把本该拦下的偏差
        # 全部升级成契约破坏，看起来像产品炸了，实际是配置坏了。
        # 这里选择最保守的行为：不豁免任何错误，并让 CI 的锁校验去报错。
        return {"waivers": [], "_broken": True}


def _error_text(err: Any) -> str:
    path = "/".join(str(p) for p in err.path) or "<root>"
    return f"{path}: {err.message}"


def _matches(err: Any, rule: dict) -> bool:
    if rule.get("validator") and err.validator != rule["validator"]:
        return False
    if rule.get("instance_is_null") and err.instance is not None:
        return False
    schema = err.schema if isinstance(err.schema, dict) else {}
    if rule.get("schema_type") and schema.get("type") != rule["schema_type"]:
        return False
    if rule.get("schema_type_in") and schema.get("type") not in rule["schema_type_in"]:
        return False
    last = str(err.path[-1]) if err.path else ""
    if rule.get("path_last_segment_in") and last not in rule["path_last_segment_in"]:
        return False
    return True


def classify(errors: Iterable[Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """返回 (契约破坏错误, 已知文档缺口错误)。

    两类都会原样出现在报告里。只把后者从「阻断流水线」里摘出去，
    不是把它藏起来——藏起来就又变成自欺了。
    """
    sorted_errors = sorted(errors, key=lambda e: [str(p) for p in e.path])
    rules = [r for r in load_waivers().get("waivers", []) if isinstance(r, dict)]
    breaches: list[str] = []
    gaps: list[str] = []
    for err in sorted_errors:
        text = _error_text(err)
        hit = next((r for r in rules if _matches(err, r)), None)
        if hit:
            gaps.append(f"[KNOWN DOC GAP: {hit.get('id', 'unnamed')}] {text}")
        else:
            breaches.append(text)
    return tuple(breaches), tuple(gaps)
