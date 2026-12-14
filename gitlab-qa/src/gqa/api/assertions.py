"""REST 响应断言库：接口用例共用的判定层。

为什么把断言单独抽一层，而不是在每条用例里就地写 `assert`：

1. **判据只有一份**。状态码、错误体形状、分页头、时间格式这些判定，
   散落在 200+ 条用例里时必然会漂移：同一类缺陷，有的用例红、有的绿，
   最后没人敢相信红灯。收敛到一处，改判据只改一处。
2. **断言本身可以被测**。`tests/unit/test_api_assertions.py` 用构造响应
   证明每个分支都会真的失败——「永远不会红的断言」在这里就会被拦下。
3. **失败信息能直接定位**。每条失败都带 `HTTP 状态 · URL · 耗时 · 响应体`，
   读报告的人不需要再去翻请求日志猜是哪一步。

约定：
- 函数名一律以 `assert_` 开头，失败抛 `AssertionError`，不返回 True/False；
- 需要继续用归一化结果时（错误文本、分页头、时间对象），返回该结果；
- 断言库只做「响应是否满足承诺」的判断，不发起请求、不吞异常。
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from gqa.api.client import Response

#: 错误体里一旦出现这些键，说明服务端把内部实现细节送出来了
LEAKY_KEYS = frozenset({"backtrace", "sql", "stack", "exception", "trace", "stacktrace"})

#: 报告里单条响应体的展示上限，避免 Allure 里贴一整页 JSON
_BODY_PREVIEW = 600


# ---------------------------------------------------------------- 上下文
def _preview(body: Any) -> str:
    if body is None:
        return "（空响应体）"
    if isinstance(body, str):
        return body[:_BODY_PREVIEW]
    try:
        return json.dumps(body, ensure_ascii=False)[:_BODY_PREVIEW]
    except (TypeError, ValueError):
        return repr(body)[:_BODY_PREVIEW]


def describe(resp: Response) -> str:
    """一行式响应摘要，拼进失败消息。"""
    return (f"HTTP {resp.status} · {resp.url} · {resp.elapsed_ms}ms · "
            f"响应体={_preview(resp.json_data)}")


def _fail(message: str, resp: Response | None = None) -> None:
    if resp is not None:
        message = f"{message}；{describe(resp)}"
    raise AssertionError(message)


# ---------------------------------------------------------------- 状态码
def assert_status(resp: Response,
                  expect: int | Iterable[int],
                  note: str = "") -> Response:
    """状态码必须落在预期集合内。

    `expect` 允许传集合，但只在「多种合法行为都能接受」时用
    （例如匿名访问公开资源可能 200、也可能 401）。能在用例里收敛成
    单一值时不要写成集合——集合越大，用例的检测力越弱。
    """
    allowed = {expect} if isinstance(expect, int) else set(expect)
    if resp.status not in allowed:
        suffix = f"（{note}）" if note else ""
        _fail(f"状态码不符：期望 {sorted(allowed)}，实际 {resp.status}{suffix}", resp)
    return resp


def assert_ok(resp: Response, expect: int = 200) -> Response:
    """成功响应：默认要求 200。创建类接口请显式传 201，别用 2xx 兜底。"""
    return assert_status(resp, expect)


# ---------------------------------------------------------------- 错误体
def error_text(body: Any) -> str:
    """把 GitLab 的几种错误体压成一段可读文本。

    19.0.1 上真实见过的四种形状：
        {"message": "404 Project Not Found"}
        {"message": {"name": ["has already been taken"]}}
        {"error": "invalid_grant"}
        {"error": "invalid_grant", "error_description": "..."}
    """
    if not isinstance(body, Mapping):
        return str(body)

    parts: list[str] = []
    for key in ("message", "error", "error_description"):
        value = body.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, Mapping):
            for field, msgs in value.items():
                if isinstance(msgs, (list, tuple)):
                    parts.append(f"{field}: {'; '.join(str(m) for m in msgs)}")
                else:
                    parts.append(f"{field}: {msgs}")
        elif isinstance(value, (list, tuple)):
            parts.append("; ".join(str(v) for v in value))
        else:
            parts.append(str(value))
    return " | ".join(p for p in parts if p)


def assert_error_envelope(body: Any) -> dict:
    """错误响应必须是「调用方能解析」的对象。

    判定三件事：
    1. 是对象而不是字符串/数组（否则客户端只能整段透传）；
    2. 带 `message` 或 `error` 键（前端提示、SDK 分类都依赖它）；
    3. 字段值非空，且不夹带 backtrace / SQL / 堆栈这类内部信息。
    """
    if not isinstance(body, dict):
        _fail(f"错误响应应为 JSON 对象，实际 {type(body).__name__}：{_preview(body)}")
    if "message" not in body and "error" not in body:
        _fail(f"错误响应缺少 message/error 字段，客户端无法取错误信息：{list(body)[:8]}")
    if not error_text(body).strip():
        _fail(f"错误响应的 message/error 为空：{_preview(body)}")

    leaked = sorted(k for k in body if str(k).lower() in LEAKY_KEYS)
    if leaked:
        _fail(f"错误响应泄露内部信息：{leaked}")
    return body


def assert_error(resp: Response,
                 status: int,
                 contains: str | None = None) -> str:
    """断言一次失败请求，返回归一化后的错误文本。

    比 `assert_error_envelope(resp.json_data)` 多做两件事：
    状态码**精确**相等（不用 4xx 兜底），以及错误文本包含指定片段。
    片段应选服务端原话里稳定的部分（如 `has already been taken`），
    不要把整句 hardcode 进来——大小写或措辞变化会让用例假红。
    """
    assert_status(resp, status)
    assert_error_envelope(resp.json_data)
    text = error_text(resp.json_data)
    if contains and contains not in text:
        _fail(f"错误文本不含预期片段 {contains!r}：实际 {text!r}", resp)
    return text


def assert_no_internal_leak(body: Any,
                            extra_keys: Iterable[str] = ()) -> None:
    """递归检查响应里是否出现内部实现信息。

    除了固定键名，还会扫「值」里的 Ruby 堆栈特征（`.rb:行号`）与
    容器内路径（`/var/opt/gitlab`）——这两类是 500 错误体最常见的泄露。
    """
    forbidden = set(LEAKY_KEYS) | {k.lower() for k in extra_keys}
    hits: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                key_l = str(key).lower()
                here = f"{path}.{key}" if path else str(key)
                if key_l in forbidden:
                    hits.append(f"字段 {here}")
                walk(value, here)
        elif isinstance(node, (list, tuple)):
            for idx, value in enumerate(node):
                walk(value, f"{path}[{idx}]")
        elif isinstance(node, str):
            if re.search(r"\.rb:\d+", node):
                hits.append(f"Ruby 堆栈 {path}")
            elif "/var/opt/gitlab" in node or "gitlab-rails" in node:
                hits.append(f"容器路径 {path}")

    walk(body, "")
    if hits:
        _fail("响应泄露内部信息：" + "；".join(hits[:5]))


# ---------------------------------------------------------------- 字段形状
def assert_id(value: Any, field: str = "id") -> int:
    """资源 id 必须是正整数：字符串 id 会让缓存键、路由拼接全部悄悄走样。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise AssertionError(f"{field} 应为整数，实际 {type(value).__name__}: {value!r}")
    if value <= 0:
        raise AssertionError(f"{field} 应为正整数，实际 {value!r}")
    return value


def assert_non_empty_str(value: Any, field: str) -> str:
    """必填文本字段：不能为空串，也不能全是空白。"""
    if not isinstance(value, str):
        raise AssertionError(f"{field} 应为字符串，实际 {type(value).__name__}: {value!r}")
    if not value.strip():
        raise AssertionError(f"{field} 不能为空白")
    return value


def assert_iso8601(value: Any, field: str = "时间字段") -> datetime:
    """时间戳必须是 ISO 8601（GitLab 统一用 UTC `...Z`）。

    只校验格式不校验时区：`+08:00` 也是合法 ISO 8601。真正该拦的是
    「本地化字符串」（`2026/11/16 10:00`）和空值——它们会让客户端解析失败，
    而失败经常被上层悄悄吞成「无更新时间」。
    """
    assert_non_empty_str(value, field)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise AssertionError(f"{field} 不是合法 ISO 8601：{value!r}（{exc}）") from None
    if parsed.tzinfo is None and not re.search(r"(Z|[+-]\d{2}:?\d{2})$", value.strip()):
        raise AssertionError(f"{field} 缺少时区信息：{value!r}")
    return parsed


def assert_list_body(resp: Response, allow_empty: bool = True) -> list:
    """列表接口必须返回数组。

    GitLab 有列表端点返回对象（`{"items": [...]}`）的历史，也有在
    权限不足时返回 `[]` 的实现；前者应判契约破坏，后者要看调用方语义。
    """
    body = resp.json_data
    if not isinstance(body, list):
        _fail(f"列表接口应返回数组，实际 {type(body).__name__}：{_preview(body)}", resp)
    if not allow_empty and not body:
        _fail("列表为空，但该用例要求至少有 1 条数据", resp)
    return body


def assert_unique(rows: Sequence[Mapping], key: str = "id") -> list:
    """翻页/合并后的列表不得重复：重复 id 意味着分页推进逻辑错了。"""
    seen: dict[Any, int] = {}
    for row in rows:
        value = row.get(key) if isinstance(row, Mapping) else None
        seen[value] = seen.get(value, 0) + 1
    dup = {k: n for k, n in seen.items() if n > 1}
    if dup:
        sample = ", ".join(f"{k}×{n}" for k, n in list(dup.items())[:5])
        raise AssertionError(f"列表存在重复 {key}：{sample}")
    return list(rows)


def assert_sorted(rows: Sequence[Mapping], key: str,
                  descending: bool = True) -> list:
    """列表排序必须与承诺一致（GitLab 默认按创建时间倒序）。

    只对同一页内可比较的值做判断；缺字段的行直接判失败，
    否则排序断言会因为取不到值而变成空操作。
    """
    values = []
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping) or key not in row:
            raise AssertionError(f"第 {idx} 行缺少排序字段 {key!r}")
        values.append(row[key])
    ordered = sorted(values, reverse=descending)
    if values != ordered:
        raise AssertionError(
            f"列表未按 {key} {'倒序' if descending else '正序'}排列："
            f"前 5 个值 {values[:5]}"
        )
    return list(rows)


# ---------------------------------------------------------------- 分页
def _header(headers: Mapping[str, str], name: str) -> str | None:
    """HTTP 头大小写不敏感；requests 转成普通 dict 后大小写会被保留。"""
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return value
    return None


def assert_pagination_headers(headers: Mapping[str, str],
                              per_page: int | None = None,
                              page: int = 1) -> dict[str, int]:
    """校验 GitLab 分页头自洽，返回解析后的数值。

    判据（六条，任意一条不成立都说明分页元信息不可信）：
    1. 五个头齐全：X-Total / X-Total-Pages / X-Per-Page / X-Page / X-Next-Page
       （X-Next-Page 在最后一页允许为空，但键必须存在）；
    2. 数值头可解析为整数；
    3. X-Per-Page 与请求一致（服务端不能偷偷改页宽）；
    4. X-Page 回显当前页；
    5. X-Total-Pages == ceil(X-Total / X-Per-Page)；X-Total=0 时 GitLab 仍回 1 页，属官方行为；
    6. 非末页时 X-Next-Page == X-Page + 1，末页时必须为空。

    「返回条数 <= per_page」不在这里判：数据不足一页时它恒真，
    服务端把 per_page 整个忽略也发现不了。
    """
    required = ("X-Total", "X-Total-Pages", "X-Per-Page", "X-Page", "X-Next-Page")
    missing = [name for name in required if _header(headers, name) is None]
    if missing:
        raise AssertionError(f"分页头缺失：{missing}（实际头：{sorted(headers)}）")

    parsed: dict[str, int] = {}
    for name in ("X-Total", "X-Total-Pages", "X-Per-Page", "X-Page"):
        raw = _header(headers, name)
        try:
            parsed[name] = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise AssertionError(f"{name} 不是整数：{raw!r}") from None

    if per_page is not None and parsed["X-Per-Page"] != per_page:
        raise AssertionError(
            f"请求 per_page={per_page}，服务端实际采纳 {parsed['X-Per-Page']}")
    if parsed["X-Page"] != page:
        raise AssertionError(
            f"请求 page={page}，X-Page 回显 {parsed['X-Page']}")

    expected_pages = (math.ceil(parsed["X-Total"] / parsed["X-Per-Page"])
                      if parsed["X-Per-Page"] else 0)
    # GitLab 对空结果集仍返回 X-Total-Pages: 1（19.0.1 实测，/users 空查询可复现）。
    # 新装的实例没有任何公开项目时就会出现这种响应；把它判 0 页会让本用例假红。
    # 这里只接受 1，仍会拦住"0 条却给出 7 页"这类真正的分页元信息错乱。
    if parsed["X-Total"] == 0 and parsed["X-Per-Page"] > 0:
        expected_pages = 1
    if parsed["X-Total-Pages"] != expected_pages:
        raise AssertionError(
            f"X-Total={parsed['X-Total']} / X-Per-Page={parsed['X-Per-Page']} "
            f"应得 {expected_pages} 页，实际 X-Total-Pages={parsed['X-Total-Pages']}")

    next_raw = _header(headers, "X-Next-Page") or ""
    if page < parsed["X-Total-Pages"]:
        if next_raw != str(page + 1):
            raise AssertionError(
                f"非末页（{page}/{parsed['X-Total-Pages']}）应给 "
                f"X-Next-Page={page + 1}，实际 {next_raw!r}")
    elif next_raw != "":
        raise AssertionError(
            f"末页（{page}/{parsed['X-Total-Pages']}）不应再给 X-Next-Page，"
            f"实际 {next_raw!r}")

    return parsed


# ---------------------------------------------------------------- 幂等/状态
def assert_effect_once(first: Response,
                       second: Response,
                       *,
                       conflict_status: Iterable[int] = (400, 404, 409)) -> None:
    """同一请求做两次：不允许「静默接受并产生第二份资源」。

    典型缺陷是重复创建返回 201 同一 id（看起来正常），或者返回 201
    但列表里多出一条。这里只守最低限度：第二次要么创建成功（2xx），
    要么明确拒绝（4xx）。返回 5xx 说明幂等性根本没被设计过。
    """
    if not (200 <= second.status < 300 or second.status in set(conflict_status)):
        _fail(
            f"重复请求返回 {second.status}，既不是成功的 2xx 也不是明确的拒绝 "
            f"{sorted(set(conflict_status))}", second)
    if 200 <= second.status < 300 and second.status == first.status:
        # 两次都成功不一定错（PUT 天然幂等），但 POST 两次成功必须由用例
        # 自己进一步断言「没有产生第二份资源」；这里不替用例做业务判断。
        return


__all__ = [
    "LEAKY_KEYS",
    "assert_effect_once",
    "assert_error",
    "assert_error_envelope",
    "assert_id",
    "assert_iso8601",
    "assert_list_body",
    "assert_no_internal_leak",
    "assert_non_empty_str",
    "assert_ok",
    "assert_pagination_headers",
    "assert_sorted",
    "assert_status",
    "assert_unique",
    "describe",
    "error_text",
]
