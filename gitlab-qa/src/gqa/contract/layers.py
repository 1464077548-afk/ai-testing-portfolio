"""两层契约校验与失败归因。

第一层【契约基准校验，不可跳过】
    用官方 OpenAPI 里的**原始 JSON Schema**（jsonschema Draft4）校验响应。
    管的是结构 / 字段 / 类型 / 必填 / 枚举。失败 = 接口返回与官方承诺不一致，
    抛 `ContractViolation`，消息带 `[CONTRACT BREACH]`，阻断流水线。
    这里没有任何 `skip` / `enabled` / `strict=False` 开关——能关掉的基准
    就不是基准。

第二层【业务断言层】
    第一层通过后，用 Pydantic 把响应解析成对象，再写 `ep.id > 0`、
    `ep.name` 非空、sha/uuid 格式这类**值**上的判断。失败抛
    `BusinessRuleViolation`，消息带 `[BUSINESS BUG]`。

两类失败在 Allure 里靠 `allure/categories.json` 头两条精确分流，
在覆盖率报告里靠 `breached` / `validated` 分开计数。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jsonschema import Draft4Validator

from gqa.contract.coverage import current as _coverage
from gqa.contract.spec import OpenAPISpec, get_spec, load_lock
from gqa.contract.waivers import classify

BREACH_TAG = "[CONTRACT BREACH]"
BUSINESS_TAG = "[BUSINESS BUG]"


class ContractViolation(AssertionError):
    """第一层失败：契约破坏（高优先级）。"""


class EndpointNotInSpec(ContractViolation):
    """官方规范里没有这个 method+path，无法做基准校验。"""


class MissingResponseSchema(ContractViolation):
    """官方规范没给该状态码定义响应结构。"""


class BusinessRuleViolation(AssertionError):
    """第二层失败：结构合规但业务值不对。"""


class ModelParseViolation(BusinessRuleViolation):
    """第二层的 Pydantic 解析失败（模型期望与响应值不一致）。"""


@dataclass(frozen=True)
class ContractResult:
    """一次基准校验的结果，供用例与报告消费。"""

    endpoint: str
    status: int
    schema_source: str
    errors: tuple[str, ...]          # 契约破坏（会阻断）
    no_body: bool = False
    known_gaps: tuple[str, ...] = ()  # 已登记的官方文档缺口（不阻断，但完整可见）

    @property
    def passed(self) -> bool:
        return not self.errors

    @property
    def error_count(self) -> int:
        return len(self.errors)


def _spec_meta() -> str:
    try:
        lock = load_lock()
        return f"GitLab {lock.get('gitlab_version')} ({lock.get('source_ref')})"
    except (OSError, ValueError):
        return "未锁定版本"


def _attach(text: str, name: str) -> None:
    """Allure 附件。没装 allure 或不在 pytest 上下文里都安静退化。"""
    try:
        import allure

        allure.attach(text, name=name, attachment_type=allure.attachment_type.TEXT)
    except Exception:  # noqa: BLE001
        pass


def assert_contract(
    body: Any,
    *,
    method: str,
    path: str,
    status: int,
    spec: OpenAPISpec | None = None,
) -> ContractResult:
    """第一层：用官方原始 JSON Schema 校验响应。

    `body` 直接传 `resp.json_data`。状态码由调用方给出（或从 Response 读），
    因为 OpenAPI 的响应是按状态码分叉的，脱离状态码谈「响应 schema」没有意义。

    校验永远执行、错误一条不少地列出来。命中偏差基线的归为「已知官方文档
    缺口」，不阻断但完整可见；其余错误一律抛 ContractViolation 阻断流水线。
    """
    spec = spec or get_spec()
    source = _spec_meta()

    match = spec.match(method, path)
    if match is None:
        msg = (
            f"{BREACH_TAG} 官方契约未收录该端点：{method.upper()} {path}。"
            f"没有基准 Schema 就不能算「契约校验通过」——请把端点补进规范基线 "
            f"或改用已收录端点。契约来源：{source}"
        )
        _attach(msg, "契约基准校验结果")
        raise EndpointNotInSpec(msg)

    schema = spec.response_schema(match, status)
    if schema is None:
        # 204/205 契约本身就没有响应体：登记为 no_body，不是「跳过」。
        if status in (204, 205):
            _coverage().record_no_body(match.key)
            result = ContractResult(match.key, status, source, (), no_body=True)
            _attach(
                f"端点：{match.key}\n状态码：{status}\n"
                f"结论：契约声明无响应体，无需 Schema 校验（已计入覆盖率）\n"
                f"契约来源：{source}",
                "契约基准校验结果",
            )
            return result
        msg = (
            f"{BREACH_TAG} 官方契约未定义 {match.key} 的 {status} 响应结构，"
            f"无法做契约基准校验。契约来源：{source}"
        )
        _coverage().record_validation(match.key, ok=False)
        _attach(msg, "契约基准校验结果")
        raise MissingResponseSchema(msg)

    validator = Draft4Validator(schema)
    breaches, gaps = classify(validator.iter_errors(body))
    ok = not breaches
    _coverage().record_validation(match.key, ok=ok)
    if gaps:
        _coverage().record_known_gaps(match.key, len(gaps))

    verdict = "通过" if ok else f"契约破坏，{len(breaches)} 项"
    if gaps:
        verdict += f"（另有 {len(gaps)} 项已登记的官方文档缺口，不阻断）"
    report_text = (
        f"端点：{match.key}\n"
        f"状态码：{status}\n"
        f"契约来源：{source}\n"
        f"Schema：{match.operation.get('operationId', '(无 operationId)')}\n"
        f"结论：{verdict}\n"
    )
    if breaches:
        report_text += "\n[契约破坏]\n" + "\n".join(
            f"  {i}. {e}" for i, e in enumerate(breaches, 1))
    if gaps:
        report_text += "\n[已知官方文档缺口]\n" + "\n".join(
            f"  {i}. {e}" for i, e in enumerate(gaps, 1))
    _attach(report_text, "契约基准校验结果")

    if not ok:
        shown = "\n".join(f"  {i}. {e}" for i, e in enumerate(breaches[:20], 1))
        more = (f"\n  … 另有 {len(breaches) - 20} 项，见 Allure 附件"
                if len(breaches) > 20 else "")
        extra = (f"\n另有 {len(gaps)} 项已登记文档缺口（见附件），不计入本次阻断"
                 if gaps else "")
        raise ContractViolation(
            f"{BREACH_TAG} {match.key} → HTTP {status}：响应与官方契约不符"
            f"（{len(breaches)} 项）\n{shown}{more}{extra}\n契约来源：{source}"
        )
    return ContractResult(match.key, status, source, breaches, known_gaps=gaps)


def assert_response_contract(
    resp: Any,
    method: str,
    path: str,
    *,
    spec: OpenAPISpec | None = None,
) -> ContractResult:
    """从框架的 Response 对象取 status/json_data 后走第一层。"""
    return assert_contract(
        getattr(resp, "json_data", resp),
        method=method,
        path=path,
        status=int(getattr(resp, "status")),
        spec=spec,
    )
