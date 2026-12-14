"""项目标签。

标签看着简单，却是最典型的「幂等语义」资源：同名重复创建必须冲突，
删除后必须查不到。这两条不测，数据工厂重跑时就会在奇怪的地方炸，
而且报错信息指向的是创建，真正的根因却是上一轮没清干净。
"""

from __future__ import annotations

import allure
import pytest

from gqa.api.assertions import assert_error, assert_id, assert_non_empty_str
from gqa.api.client import GitLabError

pytestmark = [
    pytest.mark.api,
    pytest.mark.regression,
    pytest.mark.functional,
    pytest.mark.destructive,
    pytest.mark.requires_token,
]


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("创建标签并读回")
@allure.severity(allure.severity_level.NORMAL)
def test_create_label_and_appears_in_list(data_factory, gl, a_project):
    """创建后按 id 与列表两条路径读回，字段类型和值都要一致。"""
    with allure.step("创建标签"):
        label = data_factory.label(a_project.id)

    with allure.step("校验关键字段类型"):
        assert_id(label["id"])
        assert_non_empty_str(label["name"], "标签名")
        assert isinstance(label["color"], str), f"颜色应为字符串：{label['color']!r}"

    with allure.step("列表里应能查到，且字段一致"):
        found = [l for l in gl.labels.list(a_project.id) if l["id"] == label["id"]]
        assert found, f"标签 {label['name']} 没出现在列表里"
        assert found[0]["color"] == label["color"]

    with allure.step("按 id 读回"):
        assert gl.labels.try_get(a_project.id, label["id"]).json_data["name"] == label["name"]


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("标签名必填")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.parametrize("name", ["", "   "], ids=["empty", "blank"])
def test_label_name_is_required(gl, a_project, name):
    """空名与纯空白名必须 400，标签名是项目的展示键。"""
    with allure.step(f"用空名创建（name={name!r}）"):
        with pytest.raises(GitLabError) as exc:
            gl.labels.create(a_project.id, name)
    assert exc.value.status == 400, f"空标签名应返回 400，实际 {exc.value.status}"


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("同名标签冲突")
@allure.severity(allure.severity_level.NORMAL)
def test_duplicate_label_conflicts(data_factory, gl, a_project):
    """同名再建必须 409。

    这条是数据工厂「重跑不炸」的前提：允许重复创建的话，
    同一轮里两个用例的标签会互相覆盖，表现为偶发的字段不一致。
    """
    name = data_factory.label(a_project.id)["name"]
    with allure.step(f"重复创建同名标签 {name}"):
        resp = gl.labels.create(a_project.id, name)
    assert_error(resp, 409, "already exists")


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("修改标签")
@allure.severity(allure.severity_level.NORMAL)
def test_update_label_color_and_name(data_factory, gl, a_project):
    """改名改色后回查最新值，PUT 不能静默丢弃字段。"""
    label = data_factory.label(a_project.id, color="#0033cc")

    with allure.step("改颜色与名字"):
        updated = gl.labels.update(a_project.id, label["id"],
                                   new_name=f"{label['name']}-v2", color="#ff0000")
        assert updated.status == 200

    with allure.step("读回应为最新值"):
        after = gl.labels.try_get(a_project.id, label["id"]).json_data
        assert after["color"] == "#ff0000", f"颜色没改过来：{after['color']}"
        assert after["name"].endswith("-v2")


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("删除后不可访问")
@allure.severity(allure.severity_level.NORMAL)
def test_deleted_label_is_gone(data_factory, gl, a_project):
    """删除后详情 404 且列表里不再出现，两条路径都要查。"""
    label = data_factory.label(a_project.id)
    with allure.step("删除标签"):
        gl.labels.delete(a_project.id, label["id"])

    with allure.step("详情应 404"):
        assert gl.labels.try_get(a_project.id, label["id"]).status == 404

    with allure.step("列表里也不该再有"):
        assert label["id"] not in [l["id"] for l in gl.labels.list(a_project.id)]


@allure.epic("GitLab API")
@allure.feature("标签")
@allure.story("项目不存在时的错误语义")
@allure.severity(allure.severity_level.MINOR)
def test_labels_of_missing_project_are_404(gl):
    """不存在的父资源要 404，不能是 200 + 空列表。

    返回空列表会把「拼错项目 id」伪装成「这个项目没有标签」，
    排查时会一直往权限方向想。
    """
    resp = gl.labels.try_list(99999999)
    assert_error(resp, 404, "Project Not Found")
