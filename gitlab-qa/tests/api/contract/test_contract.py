"""接口契约测试：官方 OpenAPI 驱动的两层校验。

第一层【契约基准校验，不可跳过】
    `assert_response_contract()` 把 method + path 匹配到官方 OpenAPI 的
    响应 Schema，用 jsonschema 校验原始 JSON。失败 = 契约破坏，
    抛 `[CONTRACT BREACH]`，阻断流水线。

第二层【业务断言层】
    第一层通过后再用 Pydantic 解析成对象，写 `ep.id > 0`、name 非空、
    sha/uuid 格式这类值上的判断。失败 = `[BUSINESS BUG]`。

两类失败在 Allure 里由 allure/categories.json 头两条精确分流，
在 artifacts/coverage/contract_coverage.* 里分开计数。
"""
from __future__ import annotations

import allure
import pytest

from gqa.contract import (
    BranchEntity,
    CommitEntity,
    ProjectEntity,
    VersionEntity,
    assert_response_contract,
    get_spec,
    load_lock,
    parse,
    require,
    verify_lock,
)

pytestmark = [
    pytest.mark.api,
    pytest.mark.regression,
    pytest.mark.contract,
]

LOCKED_VERSION = "19.0.1"


@allure.epic("契约")
@allure.feature("版本锁")
@allure.story("官方契约、补丁原文与版本绑定未被静默改动")
@allure.severity(allure.severity_level.BLOCKER)
def test_official_contract_is_locked():
    """CI 门禁的同款校验，在测试层再兜一次。

    校验五件事：运行时契约 sha256、规范指纹（路径/操作/definition 数）、
    绑定版本、官方原文哈希、补丁文件哈希，并从原文重算补丁验证逐字节一致。
    任何一项不符都是「有人换了基准没评审」。
    """
    problems = verify_lock(expect_version=LOCKED_VERSION)
    assert problems == [], "契约版本锁未通过：\n" + "\n".join(problems)
    lock = load_lock()
    allure.attach(
        f"GitLab {lock['gitlab_version']} ({lock['source_ref']})\n"
        f"spec sha256: {lock['sha256']}\n"
        f"路径 {lock['path_count']} / 操作 {lock['operation_count']} / "
        f"可契约校验 {lock['contractable_operations']}\n"
        f"官方原文 sha256: {lock.get('upstream_sha256', '（无）')}\n"
        f"已评审补丁 {lock.get('patch_count', 0)} 处，哈希："
        f"{lock.get('patches_sha256', '（无）')}",
        name="契约版本锁", attachment_type=allure.attachment_type.TEXT,
    )


@allure.epic("契约")
@allure.feature("版本一致性")
@allure.story("实例版本与契约锁版本并排留证")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.requires_token
def test_instance_version_is_recorded(gl):
    """把「拿哪版契约」和「测的哪版实例」并排写进报告。

    不在这里阻断：契约**文件**的版本校验由 CI 的 `--verify` 门禁负责，
    CI 的 api job（GitLab CI 与 GitHub Actions）都已钉在 19.0.1。这里仍不把
    版本一致当门禁：换靶场调试时契约测试照样有意义，但报告里必须能看见
    「拿 19.0.1 的契约测了哪个版本」，不能拿一版的结论去解释另一版的行为。
    """
    lock = load_lock()
    locked = str(lock.get("gitlab_version", "unknown"))
    resp = gl.system.version()
    body = resp.json_data if isinstance(resp.json_data, dict) else {}
    actual = str(body.get("version", "unknown"))
    aligned = actual.startswith(locked)
    assert actual != "unknown", "/version 响应里没有 version 字段，探针未生效"

    allure.attach(
        f"契约锁定：GitLab {locked}（{lock.get('source_ref')}）\n"
        f"实例实际：{actual}\n"
        f"一致性：{'一致' if aligned else '不一致 —— 契约结果需结合版本解读'}",
        name="契约/实例版本一致性", attachment_type=allure.attachment_type.TEXT,
    )


@allure.epic("契约")
@allure.feature("项目结构")
@allure.story("第一层官方基准 + 第二层业务断言")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.requires_token
@pytest.mark.destructive
def test_project_list_two_layers(gl, a_project):
    """两层顺序固定：先过官方 Schema，再谈业务值。

    用带 Token 的客户端并造一个项目，而不是依赖匿名可见的公开项目：
    CI 每次起的是全新实例，匿名列表可能为空，第二层就没有样本可做断言。
    第一层仍对同一个 GET /projects 响应做官方契约校验，基准没有放宽。
    """
    resp = gl.client.get("/projects", params={"per_page": 10}, expect=200)

    with allure.step("第一层：官方 OpenAPI 原始 JSON Schema 基准校验"):
        # 不可跳过：没有 skip/enabled/strict 开关，端点不在规范里也会红。
        result = assert_response_contract(resp, "GET", "/projects")
        assert result.passed
        assert not result.known_gaps, "运行时不应再有豁免，文档缺陷已在入库前打补丁修正"

    with allure.step("第二层：Pydantic 业务对象与值断言"):
        items = resp.json_data
        assert items, "公开项目列表为空，无法做业务断言"
        for raw in items[:10]:
            ep = parse(ProjectEntity, raw)
            require(ep.id > 0, f"项目 id 必须为正整数，实际 {ep.id!r}")
            require(ep.name.strip(), "项目 name 不能为空白")
            require(ep.url_path, "项目应有可访问的 url_path")
            if ep.namespace is not None:
                require(isinstance(ep.namespace, dict), "namespace 应为嵌套对象")
                require("id" in ep.namespace or "full_path" in ep.namespace,
                        "namespace 应带 id 或 full_path")

    allure.attach(
        f"端点：{result.endpoint}\n校验项目数：{len(items[:10])}\n"
        f"契约破坏：{result.error_count}\n运行时豁免：{len(result.known_gaps)}（零豁免）",
        name="两层校验结果", attachment_type=allure.attachment_type.TEXT,
    )


@allure.epic("契约")
@allure.feature("系统")
@allure.story("版本响应符合官方契约")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.requires_token
def test_version_two_layers(gl):
    """第一层校验官方 Schema，第二层确认主版本与 revision 可用。"""
    resp = gl.system.version()
    result = assert_response_contract(resp, "GET", "/version")
    assert result.passed

    v = parse(VersionEntity, resp.json_data)
    require(v.major >= 1, f"主版本号应为正整数，实际 {v.version!r}")
    require(v.revision, "revision 不能为空")


@allure.epic("契约")
@allure.feature("系统")
@allure.story("metadata 响应符合官方契约")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.requires_token
def test_metadata_official_contract(gl):
    """metadata 响应必须完全落在官方 Schema 内，版本信息字段不允许漂移。"""
    resp = gl.system.metadata()
    result = assert_response_contract(resp, "GET", "/metadata")
    assert result.passed


@allure.epic("契约")
@allure.feature("仓库")
@allure.story("分支与提交响应符合官方契约")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.requires_token
@pytest.mark.destructive
def test_repository_official_contract(gl, a_project):
    """空仓库返回空数组也是合法契约响应，此时只做第一层、业务断言跳过。"""
    for suffix, model in (("branches", BranchEntity), ("commits", CommitEntity)):
        path = f"/projects/{a_project.id}/repository/{suffix}"
        resp = gl.client.get(path, expect=(200, 404))
        if resp.status != 200:
            pytest.skip(f"{path} 返回 {resp.status}，仓库尚无内容")
        with allure.step(f"第一层：{path}"):
            result = assert_response_contract(resp, "GET", path)
            assert result.passed
        rows = resp.json_data if isinstance(resp.json_data, list) else []
        for raw in rows[:10]:
            ep = parse(model, raw)
            require(bool(getattr(ep, "name", None) or getattr(ep, "id", None)),
                    f"{suffix} 记录应带 name 或 id")


@allure.epic("契约")
@allure.feature("官方规范质量")
@allure.story("未纳入补丁的规范缺陷如实记录")
@allure.severity(allure.severity_level.NORMAL)
def test_official_spec_defects_are_documented():
    """只读观测：把官方 schema 自身写错的地方列进报告。

    这些地方官方文档确实写错了，但本轮没测到受影响端点，没有实测依据
    就不擅自打补丁——补丁只能修「实测命中」的字段。它们既不在补丁里，
    也没有豁免基线兜底；将来相关端点纳入契约校验时会直接暴露成契约破坏。
    这里如实列出来，是不想让「官方契约」四个字变成免检金牌。
    """
    spec = get_spec()
    findings: list[str] = []

    issues = spec.match("GET", "/projects/1/issues")
    if issues:
        schema = spec.response_schema(issues, 200) or {}
        if schema.get("type") == "object" and "items" not in schema:
            findings.append(
                "GET /projects/{id}/issues：官方 200 schema 声明 object，"
                "19.0.1 实例实际返回 array（列表接口）"
            )

    members = spec.match("GET", "/projects/1/members")
    if members:
        schema = spec.response_schema(members, 200) or {}
        items = (schema.get("items") or {}) if isinstance(schema, dict) else {}
        props = (items.get("properties") or {}) if isinstance(items, dict) else {}
        if isinstance(props.get("access_level"), dict) and \
                props["access_level"].get("type") == "string":
            findings.append(
                "GET /projects/{id}/members：官方把 access_level 声明为 string，"
                "19.0.1 实例实际返回 integer（10/20/30/40/50）"
            )

    # 弱断言：保证探针确实跑了；上游修好文档时不会误红，只需复核清单。
    assert spec.operation_count > 0
    allure.attach(
        "\n".join(findings) if findings else "本轮未发现已登记的规范缺陷（上游可能已修复）",
        name="官方规范缺陷观测", attachment_type=allure.attachment_type.TEXT,
    )


@allure.epic("契约")
@allure.feature("项目结构")
@allure.story("关键字段类型不可漂移")
@allure.severity(allure.severity_level.BLOCKER)
def test_id_field_is_integer(anon_client):
    """id 从 int 变 str 是最致命的漂移，单独留一条直白断言作双保险。

    第一层 Schema 已经会拦住它；这条存在的原因是失败信息更短、
    定位更快——报告里一眼能看到「id 类型变了」，不用去翻 schema 错误列表。
    """
    resp = anon_client.client.get("/projects", params={"per_page": 5},
                                  expect=(200, 401, 403))
    if resp.status != 200 or not resp.json_data:
        pytest.skip("无法获取项目列表")

    for item in resp.json_data[:5]:
        assert isinstance(item.get("id"), int), (
            f"项目 id 应为整数，实际 {type(item.get('id')).__name__}: {item.get('id')!r}"
        )
        assert isinstance(item.get("name"), str), "项目 name 应为字符串"


@allure.epic("契约")
@allure.feature("错误结构")
@allure.story("错误响应形状统一")
@allure.severity(allure.severity_level.NORMAL)
def test_error_body_shape(anon_client):
    """所有错误响应都该带 message，前端要靠它做提示。"""
    resp = anon_client.client.get("/user", expect=(200, 401))
    assert resp.status == 401
    body = resp.json_data
    assert isinstance(body, dict), f"错误响应应为对象，实际 {type(body)}"
    assert "message" in body or "error" in body, (
        f"错误响应缺少 message/error 字段：{list(body)[:5]}"
    )
