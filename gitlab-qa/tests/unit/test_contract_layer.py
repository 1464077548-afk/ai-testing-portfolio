"""契约层自检：不联网、不要被测系统，把框架本身的行为锁死。

这些用例回答的是「校验器自己有没有坏」，而不是「GitLab 对不对」。
没有这一层，一份写松了的 schema 会让所有契约测试恒绿——
那比没有契约测试更危险。
"""
from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft4Validator

from gqa.contract import (
    BREACH_TAG,
    BUSINESS_TAG,
    BusinessEntity,
    BusinessRuleViolation,
    ContractCoverage,
    ContractViolation,
    EndpointNotInSpec,
    MissingResponseSchema,
    ModelParseViolation,
    NonEmptyText,
    OpenAPISpec,
    Uuid,
    assert_contract,
    get_spec,
    normalize_request_path,
    parse,
    require,
    verify_lock,
    CommitEntity,
    ProjectEntity,
)
from gqa.contract.patches import (
    PatchError,
    apply_patches,
    canonical_json,
    load_patches,
)

MINI_SPEC = OpenAPISpec({
    "swagger": "2.0",
    "info": {"version": "v4"},
    "definitions": {
        "Thing": {
            "type": "object",
            "required": ["id", "name"],
            "properties": {
                "id": {"type": "integer"},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "state": {"type": "string", "enum": ["open", "closed"]},
            },
        }
    },
    "paths": {
        "/api/v4/things": {
            "get": {"responses": {"200": {"schema": {
                "type": "array", "items": {"$ref": "#/definitions/Thing"}}}}},
            "post": {"responses": {"201": {"schema": {"$ref": "#/definitions/Thing"}}}},
        },
        "/api/v4/things/{id}": {
            "get": {"responses": {"200": {"schema": {"$ref": "#/definitions/Thing"}}}},
            "delete": {"responses": {"204": {"description": "no content"}}},
        },
        "/api/v4/things/search": {
            "get": {"responses": {"200": {"schema": {
                "type": "array", "items": {"$ref": "#/definitions/Thing"}}}}},
        },
    },
})


@pytest.fixture
def fresh_cov(monkeypatch):
    """隔离全局覆盖率单例，避免自检之间互相污染。"""
    c = ContractCoverage()
    monkeypatch.setattr("gqa.contract.layers._coverage", lambda: c)
    return c


class TestRouting:
    def test_normalizes_all_path_shapes(self):
        assert normalize_request_path("/projects/12/issues/3") == "/projects/12/issues/3"
        assert normalize_request_path("/api/v4/projects/12") == "/projects/12"
        assert normalize_request_path("http://h/api/v4/projects/12?x=1") == "/projects/12"
        assert normalize_request_path("projects/12/") == "/projects/12"
        # URL 编码段不能解码，否则 namespace/project 会被撑成两级
        assert normalize_request_path("/projects/qa%2Fdemo") == "/projects/qa%2Fdemo"

    def test_method_and_path_match(self):
        assert MINI_SPEC.match("GET", "/things").key == "GET /api/v4/things"
        # HTTP 方法大小写不敏感：客户端传小写也必须命中同一条 operation
        assert MINI_SPEC.match("get", "/things").key == "GET /api/v4/things"
        assert MINI_SPEC.match("GET", "/things/12").key == "GET /api/v4/things/{id}"
        assert MINI_SPEC.match("POST", "/things").key == "POST /api/v4/things"
        assert MINI_SPEC.match("GET", "http://h/api/v4/things/12").key == \
            "GET /api/v4/things/{id}"

    def test_static_route_wins_over_placeholder(self):
        # /things/search 比 /things/{id} 更具体，不能被占位符抢走
        assert MINI_SPEC.match("GET", "/things/search").key == "GET /api/v4/things/search"

    def test_unlisted_endpoint_returns_none(self):
        assert MINI_SPEC.match("GET", "/nope") is None
        assert MINI_SPEC.match("PATCH", "/things") is None

    def test_ref_is_resolvable(self):
        m = MINI_SPEC.match("GET", "/things")
        schema = MINI_SPEC.response_schema(m, 200)
        assert schema["type"] == "array"
        assert "Thing" in schema["definitions"]
        assert not list(Draft4Validator(schema).iter_errors(
            [{"id": 1, "name": "a", "description": "x", "state": "open"}]))

    def test_real_spec_match_and_schema(self):
        spec = get_spec()
        assert spec.operation_count == 1125
        assert len(spec.contractable_operations()) == 762
        hit = spec.match("GET", "/projects/12/issues/3")
        assert hit is not None and "{issue_iid}" in hit.raw_path
        assert spec.response_schema(hit, 200) is not None
        assert spec.match("GET", "/labels/3") is None  # 官方规范漏收


class TestVersionLock:
    def test_repository_lock_is_intact(self):
        assert verify_lock(expect_version="19.0.1") == []

    def test_wrong_expected_version_is_rejected(self):
        problems = verify_lock(expect_version="18.0.0")
        assert any("绑定版本不符" in p for p in problems)

    def test_tampered_spec_is_detected(self, tmp_path, monkeypatch):
        import gqa.contract.spec as spec_mod

        docs = tmp_path / "docs"
        docs.mkdir()
        mini = {"swagger": "2.0", "info": {"version": "v4"},
                "paths": {"/api/v4/x": {"get": {"responses": {"200": {"schema": {"type": "object"}}}}}},
                "definitions": {}}
        spec_file = docs / "gitlab-openapi.json"
        spec_file.write_text(json.dumps(mini), encoding="utf-8")
        lock = spec_mod.build_lock(mini, gitlab_version="19.0.1",
                                   source_ref="v19.0.1-ee", json_path=spec_file,
                                   yaml_path=None)
        lock_file = docs / "openapi.lock.json"
        lock_file.write_text(json.dumps(lock), encoding="utf-8")

        monkeypatch.setattr(spec_mod, "ROOT", tmp_path)
        monkeypatch.setattr(spec_mod, "SPEC_PATH", spec_file)
        monkeypatch.setattr(spec_mod, "LOCK_PATH", lock_file)
        assert spec_mod.verify_lock(expect_version="19.0.1") == []

        spec_file.write_text(json.dumps(mini) + "\n", encoding="utf-8")
        problems = spec_mod.verify_lock(expect_version="19.0.1")
        assert any("sha256" in p for p in problems)


class TestFirstLayer:
    def test_valid_response_passes(self, fresh_cov):
        r = assert_contract(
            [{"id": 1, "name": "a", "description": "x", "state": "open"}],
            method="GET", path="/things", status=200, spec=MINI_SPEC,
        )
        assert r.passed and r.error_count == 0
        assert fresh_cov.validated[r.endpoint] == 1

    def test_type_drift_is_contract_breach(self, fresh_cov):
        with pytest.raises(ContractViolation) as exc:
            assert_contract(
                [{"id": "1", "name": "a", "state": "open"}],
                method="GET", path="/things", status=200, spec=MINI_SPEC,
            )
        assert BREACH_TAG in str(exc.value)
        assert "id" in str(exc.value)
        assert fresh_cov.breached

    def test_enum_and_required_are_not_waived(self, fresh_cov):
        # 零豁免：枚举越界、必填缺失一律阻断
        with pytest.raises(ContractViolation):
            assert_contract(
                [{"id": 1, "name": "a", "state": "unknown"}],
                method="GET", path="/things", status=200, spec=MINI_SPEC,
            )
        with pytest.raises(ContractViolation):
            assert_contract(
                [{"id": 1}],
                method="GET", path="/things", status=200, spec=MINI_SPEC,
            )

    def test_null_without_patch_is_contract_breach(self, fresh_cov):
        # 零豁免：MINI_SPEC 没打补丁，description 声明 string，
        # 收到 null 就是契约破坏，不再有「已知文档缺口」这条退路。
        with pytest.raises(ContractViolation) as exc:
            assert_contract(
                [{"id": 1, "name": "a", "description": None, "state": "open"}],
                method="GET", path="/things", status=200, spec=MINI_SPEC,
            )
        assert BREACH_TAG in str(exc.value)
        assert "description" in str(exc.value)

    def test_endpoint_not_in_spec_is_not_silently_skipped(self, fresh_cov):
        with pytest.raises(EndpointNotInSpec) as exc:
            assert_contract({}, method="GET", path="/nope", status=200, spec=MINI_SPEC)
        assert BREACH_TAG in str(exc.value)

    def test_missing_schema_is_not_silently_skipped(self, fresh_cov):
        with pytest.raises(MissingResponseSchema) as exc:
            assert_contract({}, method="GET", path="/things", status=418, spec=MINI_SPEC)
        assert BREACH_TAG in str(exc.value)

    def test_204_no_body_is_declared_by_contract(self, fresh_cov):
        r = assert_contract(None, method="DELETE", path="/things/1",
                            status=204, spec=MINI_SPEC)
        assert r.passed and r.no_body
        assert fresh_cov.no_body[r.endpoint] == 1

    def test_no_skip_switch_exists(self):
        """第一层不可跳过：签名里不能出现任何关闭校验的开关。"""
        params = inspect.signature(assert_contract).parameters
        forbidden = {"skip", "enabled", "strict", "verify", "bypass", "disabled"}
        assert not (set(params) & forbidden)


class TestSecondLayer:
    def test_business_assertion_failure_is_separate_class(self):
        ep = parse(ProjectEntity, {"id": 1, "name": "demo", "path": "demo"})
        assert ep.url_path == "demo"
        require(ep.id > 0, "id 为正")
        with pytest.raises(BusinessRuleViolation) as exc:
            require(ep.id < 0, "故意写错的业务期望")
        assert BUSINESS_TAG in str(exc.value)
        assert not issubclass(ContractViolation, BusinessRuleViolation)

    def test_custom_sha_validator(self):
        assert parse(CommitEntity, {"id": "a" * 40, "title": "t"}).id == "a" * 40
        with pytest.raises(ModelParseViolation) as exc:
            parse(CommitEntity, {"id": "not-a-sha", "title": "t"})
        assert BUSINESS_TAG in str(exc.value)

    def test_uuid_and_non_empty_text_validators(self):
        """Sha/Uuid/NonEmptyText 是第二层可复用的值校验器，不能是死代码。"""

        class Probe(BusinessEntity):
            token: Uuid
            title: NonEmptyText

        ok = parse(Probe, {
            "token": "123e4567-e89b-12d3-a456-426614174000",
            "title": "ok",
        })
        assert ok.title == "ok"
        for bad in (
            {"token": "not-a-uuid", "title": "ok"},
            {"token": "123e4567-e89b-12d3-a456-426614174000", "title": "   "},
        ):
            with pytest.raises(ModelParseViolation) as exc:
                parse(Probe, bad)
            assert BUSINESS_TAG in str(exc.value)

    def test_two_failure_tags_are_distinct(self, fresh_cov):
        with pytest.raises(ContractViolation) as contract_exc:
            assert_contract([{"id": "1", "name": "a"}], method="GET",
                            path="/things", status=200, spec=MINI_SPEC)
        with pytest.raises(BusinessRuleViolation) as business_exc:
            require(False, "值不对")
        assert BREACH_TAG in str(contract_exc.value)
        assert BUSINESS_TAG in str(business_exc.value)
        assert BREACH_TAG not in str(business_exc.value)
        assert BUSINESS_TAG not in str(contract_exc.value)


class TestFailureTaxonomy:
    """Allure 分类必须和异常消息对得上：两类失败不能混成一个桶。"""

    @staticmethod
    def _categories() -> list[dict]:
        path = Path(__file__).resolve().parents[2] / "allure" / "categories.json"
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _first_match(categories: list[dict], message: str) -> int | None:
        for i, cat in enumerate(categories):
            if re.search(cat.get("messageRegex", ""), message):
                return i
        return None

    def test_real_failure_messages_are_classified_by_first_two_rules(self, fresh_cov):
        """用真实异常消息匹配 categories.json，而不是只锁类名。

        Allure 按数组顺序取第一条命中的分类：头两条写反、正则写错，
        都会让「业务值不对」被报告成「契约破坏」，归因就失效了。
        """
        with pytest.raises(ContractViolation) as contract_exc:
            assert_contract([{"id": "1", "name": "a"}], method="GET",
                            path="/things", status=200, spec=MINI_SPEC)
        with pytest.raises(BusinessRuleViolation) as business_exc:
            require(False, "id 应为正数")

        cats = self._categories()
        assert "契约破坏" in cats[0]["name"]
        assert "业务逻辑" in cats[1]["name"]
        assert self._first_match(cats, str(contract_exc.value)) == 0
        assert self._first_match(cats, str(business_exc.value)) == 1
        # 交叉不命中：业务失败不能被归成契约破坏，反之亦然
        assert not re.search(cats[0]["messageRegex"], str(business_exc.value))
        assert not re.search(cats[1]["messageRegex"], str(contract_exc.value))


class TestOfficialPatches:
    """补丁本身也要能被红：改错了必须挡住，绝不能静默放宽。"""

    def test_real_patches_are_applied_to_runtime_spec(self):
        import gqa.contract.spec as spec_mod

        upstream, doc = load_patches()
        runtime = apply_patches(upstream, doc)
        assert runtime != upstream
        assert canonical_json(runtime) == spec_mod.SPEC_PATH.read_bytes()
        assert runtime["definitions"]["API_Entities_BasicProjectDetails"] \
            ["properties"]["description"]["type"] == ["string", "null"]
        assert runtime["definitions"]["API_Entities_NamespaceBasic"] \
            ["properties"]["parent_id"]["type"] == ["integer", "null"]
        # required 没被顺手删掉：补丁只改 type，不动别处
        assert "description" in runtime["definitions"] \
            ["API_Entities_BasicProjectDetails"]["required"]

    def test_patch_requires_exact_from_value(self):
        doc = {
            "schema_version": 1,
            "patches": [{"id": "bad", "operations": [{
                "op": "replace_type",
                "path": "/definitions/Thing/properties/name/type",
                "from": "integer",  # 实际是 string
                "to": ["string", "null"],
            }]}],
        }
        with pytest.raises(PatchError, match="目标值已变化"):
            apply_patches({"definitions": {"Thing": {
                "properties": {"name": {"type": "string"}}}}}, doc)

    def test_unsupported_operation_is_rejected(self):
        doc = {"schema_version": 1, "patches": [{"id": "bad", "operations": [{
            "op": "remove", "path": "/definitions/Thing",
        }]}]}
        with pytest.raises(PatchError, match="不支持的操作"):
            apply_patches({"definitions": {"Thing": {}}}, doc)

    def test_tampered_upstream_is_detected(self, tmp_path, monkeypatch):
        import gqa.contract.spec as spec_mod

        docs = tmp_path / "docs"
        docs.mkdir()
        upstream = {"swagger": "2.0", "info": {"version": "v4"},
                    "definitions": {"Thing": {"properties": {"name": {"type": "string"}}}},
                    "paths": {"/api/v4/x": {"get": {"responses": {
                        "200": {"schema": {"type": "object"}}}}}}}
        doc = {"schema_version": 1, "spec_gitlab_version": "19.0.1",
               "upstream_sha256": "",
               "patches": [{"id": "nullable-name", "operations": [{
                   "op": "replace_type",
                   "path": "/definitions/Thing/properties/name/type",
                   "from": "string", "to": ["string", "null"],
               }]}]}
        up = docs / "openapi-upstream.json"
        up.write_bytes(canonical_json(upstream))
        doc["upstream_sha256"] = __import__("hashlib").sha256(up.read_bytes()).hexdigest()
        pf = docs / "openapi-patches.json"
        pf.write_text(json.dumps(doc), encoding="utf-8")
        runtime = apply_patches(upstream, doc)
        sf = docs / "gitlab-openapi.json"
        sf.write_bytes(canonical_json(runtime))
        lock = spec_mod.build_lock(
            runtime, gitlab_version="19.0.1", source_ref="v19.0.1-ee",
            json_path=sf, yaml_path=None, upstream_path=up, patches_path=pf,
        )
        lf = docs / "openapi.lock.json"
        lf.write_text(json.dumps(lock), encoding="utf-8")
        monkeypatch.setattr(spec_mod, "ROOT", tmp_path)
        monkeypatch.setattr(spec_mod, "SPEC_PATH", sf)
        monkeypatch.setattr(spec_mod, "LOCK_PATH", lf)
        assert spec_mod.verify_lock(expect_version="19.0.1") == []

        up.write_bytes(canonical_json({**upstream, "info": {"version": "v5"}}))
        problems = spec_mod.verify_lock(expect_version="19.0.1")
        assert any("官方原文" in p for p in problems)


class TestCoverage:
    def test_called_and_validated_are_separate(self):
        c = ContractCoverage()
        spec = get_spec()
        c.record_call("GET", "/projects", spec)
        c.record_call("GET", "/labels/3", spec)  # 官方漏收
        key = spec.match("GET", "/projects").key
        c.record_validation(key, ok=True)

        report = c.report(spec)
        assert report["called_endpoints"] == 1
        assert report["validated_endpoints"] == 1
        assert report["coverage_rate"] > 0
        assert any("labels" in k for k in report["out_of_spec_calls"])
        assert "GitLab 官方契约覆盖率" in c.markdown(report, spec)

    def test_merge_worker_shards(self):
        a, b = ContractCoverage(), ContractCoverage()
        spec = get_spec()
        key = spec.match("GET", "/projects").key
        a.record_call("GET", "/projects", spec)
        a.record_validation(key, ok=True)
        b.record_call("GET", "/version", spec)
        merged = ContractCoverage()
        merged.merge(a.to_dict())
        merged.merge(b.to_dict())
        report = merged.report(spec)
        assert report["called_endpoints"] == 2
        assert report["validated_endpoints"] == 1
