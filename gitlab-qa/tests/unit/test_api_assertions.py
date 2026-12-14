"""断言库自检：证明每个分支都会真的失败。

接口用例的可信度取决于「断言有没有牙齿」。这一组用构造出来的响应对象
逐条验证断言库：正常值必须放行，异常值必须抛 AssertionError，且失败消息
里要能直接看到 URL 与响应体——否则红了也定位不到。

不依赖 GitLab 实例，所以永远可跑，是流水线第一步的一部分。
"""

from __future__ import annotations

import pytest

from gqa.api.assertions import (
    assert_error,
    assert_error_envelope,
    assert_id,
    assert_iso8601,
    assert_list_body,
    assert_no_internal_leak,
    assert_non_empty_str,
    assert_pagination_headers,
    assert_sorted,
    assert_status,
    assert_unique,
    error_text,
)
from gqa.api.client import Response


def respond(status: int, body=None, headers: dict | None = None) -> Response:
    return Response(
        status=status,
        headers=headers or {},
        json_data=body,
        elapsed_ms=12,
        url="http://gitlab.local/api/v4/projects/1",
    )


def paginated(total: int, per_page: int, page: int = 1) -> dict[str, str]:
    pages = -(-total // per_page)
    return {
        "X-Total": str(total),
        "X-Total-Pages": str(pages),
        "X-Per-Page": str(per_page),
        "X-Page": str(page),
        "X-Next-Page": str(page + 1) if page < pages else "",
    }


# ---------------------------------------------------------------- 状态码
class TestStatus:
    def test_matching_status_passes(self):
        assert_status(respond(201), 201)

    def test_collection_accepts_any_member(self):
        assert_status(respond(401), (200, 401, 403))

    def test_mismatch_reports_url_and_body(self):
        with pytest.raises(AssertionError) as exc:
            assert_status(respond(500, {"message": "boom"}), 200)
        text = str(exc.value)
        assert "500" in text and "200" in text
        assert "projects/1" in text, "失败消息必须带 URL，否则无法定位接口"
        assert "boom" in text, "失败消息必须带响应体"


# ---------------------------------------------------------------- 错误体
class TestErrorEnvelope:
    def test_string_message_passes(self):
        assert_error_envelope({"message": "404 Project Not Found"})

    def test_field_message_passes(self):
        assert_error_envelope({"message": {"name": ["has already been taken"]}})

    def test_oauth_error_passes(self):
        assert_error_envelope({"error": "invalid_grant",
                               "error_description": "refresh token revoked"})

    def test_plain_string_body_rejected(self):
        with pytest.raises(AssertionError, match="JSON 对象"):
            assert_error_envelope("404 Not Found")

    def test_missing_message_rejected(self):
        with pytest.raises(AssertionError, match="message/error"):
            assert_error_envelope({"id": 1})

    def test_empty_message_rejected(self):
        with pytest.raises(AssertionError, match="为空"):
            assert_error_envelope({"message": ""})

    def test_leaky_key_rejected(self):
        with pytest.raises(AssertionError, match="内部信息"):
            assert_error_envelope({"message": "500", "backtrace": ["a.rb:12"]})


class TestErrorText:
    def test_flattens_nested_message(self):
        text = error_text({"message": {"name": ["taken"], "path": ["invalid"]}})
        assert "name: taken" in text and "path: invalid" in text

    def test_flattens_oauth_pair(self):
        text = error_text({"error": "invalid_grant",
                           "error_description": "revoked"})
        assert "invalid_grant" in text and "revoked" in text

    def test_error_assertion_checks_status_and_substring(self):
        resp = respond(400, {"message": {"key": ["has already been taken"]}})
        text = assert_error(resp, 400, "has already been taken")
        assert "key" in text

    def test_wrong_status_is_not_treated_as_any_4xx(self):
        with pytest.raises(AssertionError, match="期望 \\[404\\]"):
            assert_error(respond(400, {"message": "bad"}), 404)

    def test_missing_substring_fails(self):
        with pytest.raises(AssertionError, match="预期片段"):
            assert_error(respond(404, {"message": "404 Not Found"}), 404,
                         "Project Not Found")


# ---------------------------------------------------------------- 字段
class TestFields:
    def test_string_id_rejected(self):
        with pytest.raises(AssertionError, match="应为整数"):
            assert_id("1")

    def test_bool_is_not_an_id(self):
        with pytest.raises(AssertionError, match="应为整数"):
            assert_id(True)

    def test_zero_id_rejected(self):
        with pytest.raises(AssertionError, match="正整数"):
            assert_id(0)

    def test_positive_id_returned(self):
        assert assert_id(42) == 42

    def test_blank_text_rejected(self):
        with pytest.raises(AssertionError, match="空白"):
            assert_non_empty_str("   ", "name")

    def test_iso_z_parsed(self):
        parsed = assert_iso8601("2026-11-16T10:30:00.000Z", "created_at")
        assert parsed.year == 2026 and parsed.utcoffset() is not None

    def test_iso_offset_parsed(self):
        assert assert_iso8601("2026-11-16T18:30:00+08:00")

    def test_localized_string_rejected(self):
        with pytest.raises(AssertionError, match="ISO 8601"):
            assert_iso8601("2026/11/16 10:30")

    def test_naive_timestamp_rejected(self):
        with pytest.raises(AssertionError, match="时区"):
            assert_iso8601("2026-11-16T10:30:00")


# ---------------------------------------------------------------- 列表
class TestLists:
    def test_non_list_rejected(self):
        with pytest.raises(AssertionError, match="数组"):
            assert_list_body(respond(200, {"items": []}))

    def test_empty_allowed_by_default(self):
        assert assert_list_body(respond(200, [])) == []

    def test_duplicate_ids_rejected(self):
        with pytest.raises(AssertionError, match="重复"):
            assert_unique([{"id": 1}, {"id": 1}, {"id": 2}])

    def test_unique_ids_pass(self):
        rows = [{"id": 2}, {"id": 1}]
        assert assert_unique(rows) == rows

    def test_descending_order_passes(self):
        assert_sorted([{"id": 3}, {"id": 2}, {"id": 1}], "id")

    def test_wrong_order_rejected(self):
        with pytest.raises(AssertionError, match="倒序"):
            assert_sorted([{"id": 1}, {"id": 3}], "id")

    def test_missing_sort_field_rejected(self):
        with pytest.raises(AssertionError, match="排序字段"):
            assert_sorted([{"id": 1}, {"name": "x"}], "id")


# ---------------------------------------------------------------- 分页头
class TestPaginationHeaders:
    def test_consistent_headers_pass(self):
        parsed = assert_pagination_headers(paginated(45, 20), per_page=20)
        assert parsed["X-Total"] == 45 and parsed["X-Total-Pages"] == 3

    def test_last_page_has_no_next(self):
        assert_pagination_headers(paginated(45, 20, page=3), per_page=20, page=3)

    def test_empty_collection_reports_one_page(self):
        # 19.0.1 实测：空结果集 X-Total=0 但 X-Total-Pages=1。
        # 断言库若按 ceil(0/20)=0 判，新装实例的只读分页用例会假红。
        headers = paginated(0, 20)
        headers["X-Total-Pages"] = "1"
        parsed = assert_pagination_headers(headers, per_page=20)
        assert parsed["X-Total-Pages"] == 1

    def test_empty_collection_with_many_pages_rejected(self):
        # 放宽空集合只到「1 页」，不能把明显错乱的分页元信息也放过去。
        headers = paginated(0, 20)
        headers["X-Total-Pages"] = "7"
        with pytest.raises(AssertionError, match="X-Total-Pages"):
            assert_pagination_headers(headers, per_page=20)

    def test_missing_header_rejected(self):
        headers = paginated(45, 20)
        headers.pop("X-Total-Pages")
        with pytest.raises(AssertionError, match="分页头缺失"):
            assert_pagination_headers(headers)

    def test_per_page_mismatch_rejected(self):
        with pytest.raises(AssertionError, match="实际采纳"):
            assert_pagination_headers(paginated(45, 20), per_page=50)

    def test_total_pages_inconsistent_rejected(self):
        headers = paginated(45, 20)
        headers["X-Total-Pages"] = "9"
        with pytest.raises(AssertionError, match="X-Total-Pages"):
            assert_pagination_headers(headers)

    def test_missing_next_link_on_middle_page_rejected(self):
        headers = paginated(45, 20)
        headers["X-Next-Page"] = ""
        with pytest.raises(AssertionError, match="X-Next-Page=2"):
            assert_pagination_headers(headers)

    def test_next_link_on_last_page_rejected(self):
        headers = paginated(45, 20, page=3)
        headers["X-Next-Page"] = "4"
        with pytest.raises(AssertionError, match="不应再给"):
            assert_pagination_headers(headers, page=3)

    def test_case_insensitive_header_lookup(self):
        headers = {k.lower(): v for k, v in paginated(3, 20).items()}
        assert_pagination_headers(headers, per_page=20)


# ---------------------------------------------------------------- 泄露
class TestLeakScan:
    def test_ruby_backtrace_detected(self):
        with pytest.raises(AssertionError, match="Ruby 堆栈"):
            assert_no_internal_leak({"message": "/srv/gitlab/app/models/x.rb:42:in `save'"})

    def test_container_path_detected(self):
        with pytest.raises(AssertionError, match="容器路径"):
            assert_no_internal_leak({"error": "无法写入 /var/opt/gitlab/git-data"})

    def test_nested_key_detected(self):
        with pytest.raises(AssertionError, match="exception"):
            assert_no_internal_leak({"data": {"exception": "NoMethodError"}})

    def test_clean_body_passes(self):
        assert_no_internal_leak({"id": 1, "name": "proj", "created_at": "2026-11-16T10:00:00.000Z"})
