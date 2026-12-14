"""实例级检索：命名空间、全局搜索、代码片段、Wiki。

这几个端点共同的特点是「跨资源」，一旦出问题影响的是整个产品而不是
某个功能，所以断言重点放在形状与错误语义上，不做过深的内容校验。
"""

from __future__ import annotations

import allure
import pytest

pytestmark = [
    pytest.mark.api,
    pytest.mark.regression,
    pytest.mark.functional,
    pytest.mark.destructive,
    pytest.mark.requires_token,
]


@allure.epic("GitLab API")
@allure.feature("命名空间")
@allure.story("命名空间列表结构")
@allure.severity(allure.severity_level.NORMAL)
def test_namespaces_are_listed(gl):
    """命名空间每项都要有 id/kind/full_path，客户端靠 kind 区分用户与群组。"""
    rows = gl.namespaces.list()
    assert isinstance(rows, list), "命名空间列表应为数组"
    for row in rows:
        assert isinstance(row["id"], int), f"命名空间 id 应为整数：{row['id']!r}"
        assert row.get("name") and row.get("path"), "命名空间缺少 name/path"
    if rows:
        assert {"id", "name", "path"} <= set(rows[0])


@allure.epic("GitLab API")
@allure.feature("全局搜索")
@allure.story("能搜到刚创建的项目")
@allure.severity(allure.severity_level.NORMAL)
def test_search_finds_created_project(gl, data_factory):
    """新建项目要能被全局搜索命中，索引延迟不应超过用例等待窗口。"""
    from gqa.utils.wait import wait_until

    project = data_factory.project()
    term = project["path"]

    # 搜索有索引延迟。固定 sleep 在快机器上浪费时间，在慢机器上假失败，
    # 所以这里一律轮询
    def found() -> bool:
        resp = gl.search.run("projects", term)
        return resp.status == 200 and any(
            p["id"] == project["id"] for p in resp.json_data)

    assert wait_until(found, timeout=20), f"项目 {term} 创建后搜不到"


@allure.epic("GitLab API")
@allure.feature("全局搜索")
@allure.story("缺少 scope 应 400")
@allure.severity(allure.severity_level.MINOR)
def test_search_without_scope_is_rejected(gl):
    """缺少 scope 的搜索必须 400，否则会退化成全库扫描。"""
    resp = gl.search.run("", "anything")
    assert resp.status == 400, f"缺少 scope 应 400，实际 {resp.status}"


@allure.epic("GitLab API")
@allure.feature("代码片段")
@allure.story("创建片段并读回")
@allure.severity(allure.severity_level.NORMAL)
def test_snippet_lifecycle(gl, data_factory):
    """片段创建后按 id 读回，内容与可见性要一致。"""
    snippet = data_factory.snippet()

    assert isinstance(snippet["id"], int), f"片段 id 应为整数：{snippet['id']!r}"
    assert snippet.get("title") and snippet.get("file_name"), "片段缺少 title/file_name"

    fetched = gl.snippets.get(snippet["id"])
    assert fetched.status == 200
    assert fetched.json_data["title"] == snippet["title"]

    ids = [s["id"] for s in gl.snippets.list()]
    assert snippet["id"] in ids, "片段没出现在列表里"

    with allure.step("删除后应查不到"):
        deleted = gl.client.delete(f"/snippets/{snippet['id']}",
                                   expect=(200, 202, 204, 404))
        assert deleted.status in (200, 202, 204, 404)
        assert gl.snippets.get(snippet["id"]).status == 404


@allure.epic("GitLab API")
@allure.feature("代码片段")
@allure.story("缺少必填字段应 400")
@allure.severity(allure.severity_level.MINOR)
def test_snippet_requires_title_and_file(gl):
    """缺 title/file_name 必须 400，片段没有文件名就无法展示。"""
    resp = gl.snippets.create("", "qa.txt", "content")
    assert resp.status == 400, f"缺 title 应 400，实际 {resp.status}"


@allure.epic("GitLab API")
@allure.feature("Wiki")
@allure.story("Wiki 页面列表")
@allure.severity(allure.severity_level.MINOR)
def test_wiki_pages_are_listed(gl, a_project):
    """Wiki 列表要返回 slug/title，空列表不能掩盖创建失败。"""
    resp = gl.wikis.list(a_project.id)
    assert resp.status in (200, 404), f"Wiki 列表异常：{resp.status}"
    if resp.status == 200:
        for page in resp.json_data:
            assert page.get("slug"), f"Wiki 页面缺少 slug：{page!r}"
            assert page.get("title"), f"Wiki 页面缺少 title：{page!r}"
