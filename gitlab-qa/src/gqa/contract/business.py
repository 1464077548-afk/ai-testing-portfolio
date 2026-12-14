"""第二层：Pydantic 业务断言层。

第一层保证「响应长得像官方承诺」，这一层才关心「值对不对」：
`ep.id > 0`、`ep.name` 非空、sha / uuid 格式、嵌套字段访问。

模型刻意保持宽松（extra="allow"）：上游多给字段是好事，不该由业务层拦。
类型严格性由第一层的原始 Schema 负责，所以 Pydantic 默认的 lax 转换
在这里不会掩盖漂移——`id` 要是真从 int 变成了 "1"，第一层已经先红了。

任何一层的失败都必须能被归因区分，所以解析失败统一包装成
`ModelParseViolation`（消息带 `[BUSINESS BUG]`），不会裸抛
`pydantic.ValidationError` 让报告把它归成「测试代码问题」。
"""
from __future__ import annotations

import re
from typing import Annotated, Any, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, ValidationError

from gqa.contract.layers import BUSINESS_TAG, BusinessRuleViolation, ModelParseViolation

T = TypeVar("T", bound=BaseModel)

_SHA_RE = re.compile(r"^(?:[0-9a-f]{7,12}|[0-9a-f]{40})$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _check_sha(value: str) -> str:
    if not _SHA_RE.match(value):
        raise ValueError(f"不是合法的 commit sha：{value!r}")
    return value


def _check_uuid(value: str) -> str:
    if not _UUID_RE.match(value):
        raise ValueError(f"不是合法的 uuid：{value!r}")
    return value


def _check_non_empty(value: str) -> str:
    if not value.strip():
        raise ValueError("不能为空字符串")
    return value


# 可复用的自定义业务校验器，直接当字段类型用即可
Sha = Annotated[str, AfterValidator(_check_sha)]
Uuid = Annotated[str, AfterValidator(_check_uuid)]
NonEmptyText = Annotated[str, AfterValidator(_check_non_empty)]


class BusinessEntity(BaseModel):
    """业务实体基类：只约束用到的字段，其余放行。"""

    model_config = ConfigDict(extra="allow")


class VersionEntity(BusinessEntity):
    version: str
    revision: str

    @property
    def major(self) -> int:
        return int(self.version.split(".")[0])


class ProjectEntity(BusinessEntity):
    id: int
    name: NonEmptyText
    path: NonEmptyText
    path_with_namespace: str | None = None
    visibility: str | None = None
    created_at: str | None = None
    web_url: str | None = None
    namespace: dict | None = None

    @property
    def url_path(self) -> str:
        return self.path_with_namespace or self.path


class IssueEntity(BusinessEntity):
    id: int
    iid: int
    project_id: int
    title: NonEmptyText
    state: str
    created_at: str | None = None
    author: dict | None = None

    @property
    def is_open(self) -> bool:
        return self.state == "opened"


class CommitEntity(BusinessEntity):
    id: Sha
    short_id: str | None = None
    title: str
    message: str | None = None
    author_name: str | None = None
    created_at: str | None = None


class BranchEntity(BusinessEntity):
    name: NonEmptyText
    merged: bool = False
    protected: bool = False
    default: bool = False
    commit: dict | None = None


class ErrorEntity(BusinessEntity):
    message: Any = None


def parse(model: type[T], raw: Any) -> T:
    """把响应解析成业务对象。失败 = 业务逻辑层问题，不是契约破坏。"""
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()[:10]
        )
        raise ModelParseViolation(
            f"{BUSINESS_TAG} 业务模型 {model.__name__} 解析失败：{details}"
        ) from exc


def require(condition: Any, message: str) -> None:
    """业务断言辅助。失败消息统一带 `[BUSINESS BUG]`，便于 Allure 归类。"""
    if not condition:
        raise BusinessRuleViolation(f"{BUSINESS_TAG} {message}")
