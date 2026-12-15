"""契约覆盖率采集：回答「官方定义的端点，有多少被真正调用并校验过」。

与 `gqa/api/coverage.py` 的分工：

- 那边统计「框架调过哪些接口」，分母是**手工维护的 catalog**；
- 这里统计「官方契约被验证了多少」，分母是 **OpenAPI 里有 2xx 响应 schema 的操作**。

两个口径都要保留：调用过 ≠ 校验过。只发请求不做契约基准校验，
在报告里只能算 called，不能算 validated——否则覆盖率会替「没写断言」
背书，那是最容易自欺的一种度量。
"""
from __future__ import annotations

import datetime
import threading
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gqa.contract.spec import OpenAPISpec


class ContractCoverage:
    """一次会话内累积的契约验证情况。线程安全（client 可能被并发调用）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.called: Counter[str] = Counter()
        self.validated: Counter[str] = Counter()
        self.breached: Counter[str] = Counter()
        self.no_body: Counter[str] = Counter()
        self.known_gaps: Counter[str] = Counter()
        self.out_of_spec: Counter[str] = Counter()

    # ------------------------------------------------------------ 采集
    def record_call(self, method: str, path: str, spec: "OpenAPISpec") -> str | None:
        """登记一次真实调用。由 GitLabClient 埋点，失败绝不影响请求。"""
        match = spec.match(method, path)
        key = match.key if match else None
        label = f"{method.upper()} {path}"
        with self._lock:
            if key:
                self.called[key] += 1
            else:
                self.out_of_spec[label] += 1
        return key

    def record_validation(self, key: str, *, ok: bool) -> None:
        """登记一次第一层契约基准校验的结果。"""
        with self._lock:
            if ok:
                self.validated[key] += 1
            else:
                self.breached[key] += 1

    def record_no_body(self, key: str) -> None:
        """契约声明该状态码无响应体（如 204）。不是「跳过」，是契约本身如此。"""
        with self._lock:
            self.no_body[key] += 1
            self.validated[key] += 1

    def record_known_gaps(self, key: str, count: int) -> None:
        """登记「被当作文档缺口放行」的错误条数。

        正式流程里文档缺陷已在入库前由受锁补丁修正，这里恒为 0。
        保留计数器与报告列，是为了让意外出现的豁免暴露出来——
        它一旦非 0，说明有人在运行时偷偷放宽了校验。
        """
        if count <= 0:
            return
        with self._lock:
            self.known_gaps[key] += count

    # ------------------------------------------------------------ 合并
    def merge(self, data: dict) -> None:
        """xdist 分片合并。worker 各自采集，主进程汇总后才是真实覆盖率。"""
        with self._lock:
            for field in ("called", "validated", "breached", "no_body",
                          "known_gaps", "out_of_spec"):
                target = getattr(self, field)
                for k, v in (data.get(field) or {}).items():
                    target[k] += int(v)

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "called": dict(self.called),
                "validated": dict(self.validated),
                "breached": dict(self.breached),
                "no_body": dict(self.no_body),
                "known_gaps": dict(self.known_gaps),
                "out_of_spec": dict(self.out_of_spec),
            }

    # ------------------------------------------------------------ 报告
    def report(self, spec: "OpenAPISpec") -> dict:
        from gqa.contract.spec import load_lock

        denominator = spec.contractable_operations()
        total_keys = {op.key for op in denominator}
        with self._lock:
            validated_keys = {k for k in self.validated if k in total_keys}
            called_keys = {k for k in self.called if k in total_keys}
            breached_keys = {k for k in self.breached if k in total_keys}
            payload = {
                "called": dict(self.called),
                "validated": dict(self.validated),
                "breached": dict(self.breached),
                "no_body": dict(self.no_body),
                "known_gaps": dict(self.known_gaps),
                "out_of_spec": dict(self.out_of_spec),
            }
        try:
            lock = load_lock()
        except (OSError, ValueError):
            lock = {}

        missing = sorted(total_keys - validated_keys)
        return {
            "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "spec_version": lock.get("gitlab_version", "unknown"),
            "source_ref": lock.get("source_ref", "unknown"),
            "spec_sha256": lock.get("sha256", ""),
            "total_endpoints_in_spec": spec.operation_count,
            "total_contractable_endpoints": len(total_keys),
            "called_endpoints": len(called_keys),
            "validated_endpoints": len(validated_keys),
            "breached_endpoints": len(breached_keys),
            "coverage_rate": round(len(validated_keys) / len(total_keys), 4) if total_keys else 0.0,
            "call_rate": round(len(called_keys) / len(total_keys), 4) if total_keys else 0.0,
            "breached": sorted(breached_keys),
            "known_gap_endpoints": sorted(k for k in payload["known_gaps"] if k in total_keys),
            "known_gap_errors": sum(payload["known_gaps"].values()),
            "out_of_spec_calls": payload["out_of_spec"],
            "no_body_endpoints": sorted(k for k in payload["no_body"] if k in total_keys),
            "missing_endpoints": missing,
            "raw": payload,
        }

    def summary_lines(self, report: dict) -> list[str]:
        return [
            f"契约覆盖率 {report['validated_endpoints']}/{report['total_contractable_endpoints']}"
            f" = {report['coverage_rate']:.1%}"
            f"（官方可校验端点 {report['total_contractable_endpoints']}，"
            f"本轮校验通过 {report['validated_endpoints']}）",
            f"调用覆盖 {report['call_rate']:.1%}，"
            f"契约破坏端点 {report['breached_endpoints']} 个，"
            f"运行时豁免 {report['known_gap_errors']} 项（文档缺陷由受锁补丁在入库前修正），"
            f"规范外调用 {len(report['out_of_spec_calls'])} 类",
        ]

    def markdown(self, report: dict, spec: "OpenAPISpec") -> str:
        """按 OpenAPI tag 分组，未覆盖端点显式列出——这是改进清单。"""
        total_keys = {op.key for op in spec.contractable_operations()}
        validated = set(report["raw"]["validated"])
        called = set(report["raw"]["called"])
        breached = set(report["raw"]["breached"])
        by_tag: dict[str, list] = {}
        for op in spec.contractable_operations():
            tag = (op.tags[0] if op.tags else "untagged")
            by_tag.setdefault(tag, []).append(op)

        lines = [
            "# GitLab 官方契约覆盖率",
            "",
            f"- 契约来源：**GitLab {report['spec_version']}**（{report['source_ref']}）",
            f"- 规范指纹：`{report['spec_sha256'][:16]}…`",
            f"- 官方定义操作：**{report['total_endpoints_in_spec']}**，"
            f"其中有 2xx 响应 Schema、可做契约基准校验：**{report['total_contractable_endpoints']}**",
            f"- 本轮调用过：**{report['called_endpoints']}**（{report['call_rate']:.1%}）",
            f"- 本轮**完成契约基准校验**：**{report['validated_endpoints']}**"
            f"（{report['coverage_rate']:.1%}）",
            f"- 契约破坏端点：**{report['breached_endpoints']}**",
            f"- 运行时豁免（应为 0；文档缺陷由受锁补丁在入库前修正）："
            f"**{report['known_gap_errors']}** 项 / {len(report['known_gap_endpoints'])} 个端点",
            "",
            "> 口径：分母只取官方定义了 2xx JSON 响应 Schema 的操作。"
            "「调用过」只发请求，「校验过」还跑了第一层 jsonschema 基准校验。"
            "两者都不含第二层业务断言——断言强弱是另一个问题。",
            "",
            "## 按模块（官方 tag）",
            "",
            "| 模块 | 已校验 | 可校验端点 | 覆盖率 |",
            "| --- | --- | --- | --- |",
        ]
        for tag in sorted(by_tag):
            ops = by_tag[tag]
            hit = sum(1 for op in ops if op.key in validated)
            lines.append(f"| {tag} | {hit} | {len(ops)} | {hit / len(ops):.0%} |")

        if breached & total_keys:
            lines += ["", "## 契约破坏（高优先级）", "",
                      "| 端点 | 破坏次数 |", "| --- | --- |"]
            for key in sorted(breached & total_keys):
                lines.append(f"| `{key}` | {report['raw']['breached'][key]} |")

        gaps = report["raw"]["known_gaps"]
        if gaps:
            lines += ["", "## 运行时豁免错误（不应发生）", "",
                      "出现在这里说明有错误被当作文档缺口放行。正式的文档缺陷已在契约入库前"
                      "由 `docs/openapi-patches.json` 修正，运行时应当是零豁免。", "",
                      "| 端点 | 缺口错误数 |", "| --- | --- |"]
            for key in sorted(gaps):
                lines.append(f"| `{key}` | {gaps[key]} |")

        lines += ["", "## 已校验端点", "",
                  "| 端点 | 校验次数 | 调用次数 |", "| --- | --- | --- |"]
        for key in sorted(validated & total_keys):
            lines.append(
                f"| `{key}` | {report['raw']['validated'][key]} | "
                f"{report['raw']['called'].get(key, 0)} |"
            )

        missing = [k for k in report["missing_endpoints"]]
        if missing:
            lines += ["", f"## 未覆盖端点（改进清单，共 {len(missing)} 条）", "",
                      "| 端点 |", "| --- |"]
            lines.extend(f"| `{k}` |" for k in missing)

        out_of_spec = report["out_of_spec_calls"]
        if out_of_spec:
            lines += ["", "## 规范外调用", "",
                      "官方 openapi_v2 是自动生成的子集，实测漏收了 labels / milestones / "
                      "notes / users 等核心接口。这些调用没有官方 Schema 可校验，"
                      "**不会被静默计入覆盖率**，需要单独补基线或推动上游补全规范。", "",
                      "| 调用 | 次数 |", "| --- | --- |"]
            for key, count in sorted(out_of_spec.items()):
                lines.append(f"| `{key}` | {count} |")

        if report["no_body_endpoints"]:
            lines += ["", "## 契约声明无响应体的端点", "",
                      "这些不是跳过校验，而是官方契约对该状态码没有定义响应 Schema。", ""]
            lines.extend(f"- `{k}`" for k in report["no_body_endpoints"])
        return "\n".join(lines) + "\n"


_COVERAGE = ContractCoverage()


def current() -> ContractCoverage:
    return _COVERAGE


def record_call(method: str, path: str, spec: "OpenAPISpec") -> str | None:
    """供 GitLabClient 埋点。异常一律吞掉：统计不该让业务请求失败。"""
    try:
        return _COVERAGE.record_call(method, path, spec)
    except Exception:  # noqa: BLE001
        return None
