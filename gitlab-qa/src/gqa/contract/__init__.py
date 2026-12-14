"""官方契约驱动的接口契约测试（框架内唯一的 Schema 来源）。

用法（两层顺序固定，第一层不可跳过）：

    from gqa.contract import assert_response_contract, parse, require, ProjectEntity

    resp = gl.projects.get(pid)
    assert_response_contract(resp, "GET", f"/projects/{pid}")   # 第一层
    ep = parse(ProjectEntity, resp.json_data)                    # 第二层
    require(ep.id > 0, "项目 id 必须为正整数")

框架里不再有第二套手写 JSON Schema：结构校验只认官方 OpenAPI，
业务值断言走下面这层 Pydantic 模型。
"""
from __future__ import annotations

from gqa.contract.business import (
    BusinessEntity,
    CommitEntity,
    BranchEntity,
    ErrorEntity,
    IssueEntity,
    NonEmptyText,
    ProjectEntity,
    Sha,
    Uuid,
    VersionEntity,
    parse,
    require,
)
from gqa.contract.coverage import ContractCoverage, current
from gqa.contract.layers import (
    BREACH_TAG,
    BUSINESS_TAG,
    BusinessRuleViolation,
    ContractResult,
    ContractViolation,
    EndpointNotInSpec,
    MissingResponseSchema,
    ModelParseViolation,
    assert_contract,
    assert_response_contract,
)
from gqa.contract.spec import (
    OpenAPISpec,
    OperationMatch,
    build_lock,
    get_spec,
    load_lock,
    normalize_request_path,
    reset_spec_cache,
    verify_lock,
)

__all__ = [
    "assert_contract",
    "assert_response_contract",
    "ContractResult",
    "ContractViolation",
    "EndpointNotInSpec",
    "MissingResponseSchema",
    "BusinessRuleViolation",
    "ModelParseViolation",
    "BREACH_TAG",
    "BUSINESS_TAG",
    "parse",
    "require",
    "BusinessEntity",
    "ProjectEntity",
    "IssueEntity",
    "VersionEntity",
    "CommitEntity",
    "BranchEntity",
    "ErrorEntity",
    "Sha",
    "Uuid",
    "NonEmptyText",
    "OpenAPISpec",
    "OperationMatch",
    "get_spec",
    "load_lock",
    "verify_lock",
    "build_lock",
    "normalize_request_path",
    "reset_spec_cache",
    "ContractCoverage",
    "current",
]
