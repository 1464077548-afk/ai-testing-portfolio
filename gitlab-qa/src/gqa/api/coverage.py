"""接口覆盖率采集。

三件事：
1. 归一化：把真实请求路径里的具体值换成占位符，/projects/1000/issues/3
   和 /projects/1001/issues/7 应当算作同一个端点，否则覆盖率永远接近 0；
2. 命中登记：每次请求后对照 catalog 找归属端点，计数 +1；
3. 目录外调用单独记录：框架调了没登记的端点，是目录该补还是用例写野了，
   必须让人看见，不能悄悄丢掉。

统计口径刻意只用「发出过请求」作为命中标准：断言强弱是另一回事，
覆盖率回答的是「这些接口有没有被测到」这一个问。
"""

from __future__ import annotations

import re
import threading
from urllib.parse import unquote, urlparse

from gqa.api.catalog import CATALOG, Endpoint

# 40 位 hex：commit sha
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")  #恰好 40 个小写 0-9 /a-f  ❌ 示例：少于 40 位、带大写、中间有横线、前后有空格
# 8 位短 sha
_SHORT_SHA_RE = re.compile(r"^[0-9a-f]{7,12}$") #### Git 短 commit SHA 规则：**7～12 位小写十六进制**
# UUID
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def normalize_path(path: str) -> str:
    """把路径里的具体值换成占位符。

    URL 编码过的 namespace（qa-org%2Fproj）必须整段认成 {path}：
    它是「按完整路径访问」这条独立语义，和按 id 访问不是一回事，
    混在一起算会让覆盖率虚高。
    典型场景：抓日志里真实请求路径 `/api/v4/labels/123` → 归一化成 `/labels/{id}`，然后匹配到 `Endpoint("GET", "/labels/{id}", ...)`，统计接口调用覆盖率。
    - 输入：`/api/v4/labels/123` → 输出：`/labels/{id}`
- 输入：`/api/v4/projects/qa-org%2Fdemo-proj` → `qa-org%2Fdemo-proj` 解码后带 `/` → 输出：`/projects/{path}`
- 输入：`/api/v4/blobs/a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2` → `/blobs/{sha}`
- 输入：`/api/v4/users/550e8400-e29b-41d4-a716-446655440000` → `/users/{uuid}`
    """
    if "://" in path:
        path = urlparse(path).path ##果传的是完整 url（`https://gitlab.test/api/v4/labels/123`），提取出 `/api/v4/labels/123` 路径部分，丢掉域名、协议。
    # 去掉 /api/v4 前缀：目录里存的是端点相对路径
    path = re.sub(r"^/api/v\d+", "", path) 
    path = path.split("?")[0]
    path = path.rstrip("/") or "/"  # 去掉尾部斜杠，确保路径以斜杠开头。
    #- 如果 `rstrip` 之后得到非空字符串 → 用本身
    #- 如果 `rstrip` 之后得到空字符串（原路径就是 `/`）→ 变成 `"/"`

    segs: list[str] = []
    for seg in path.split("/"):
        if not seg:
            segs.append("")
            continue
        decoded = unquote(seg)   #**URL 解码**，把 URL 编码后的字符串还原成原始字符。
        # URL 里一些特殊字符不能直接放路径，会被百分号编码：`%` + 两位十六进制。
        # 最典型就是：`%2F` = `/`
        if "%2F" in seg.upper() or "/" in decoded:
            segs.append("{path}")
        elif seg.isdigit():
            segs.append("{id}")
        elif _SHA_RE.match(seg):
            segs.append("{sha}")
        elif _UUID_RE.match(seg):
            segs.append("{uuid}")
        else:
            segs.append(seg)
    return "/".join(segs)


# 归一化会真正替换成字面量的占位符：它们在路径里就是 "{id}" 这几个字符，
# 必须按字面量匹配。若统一按「任意一段」处理，GET /projects/{id} 会抢走
# GET /projects/{path} 的命中——两者在 URL 里都是一段，
# 于是覆盖率看起来挺高，实际「按路径访问」这条语义从没被测到过。
_LITERAL_PLACEHOLDERS = {"{id}", "{path}", "{sha}", "{uuid}"}


def _template_regex(template: str) -> re.Pattern[str]:
    """目录模板 → 正则。"""
    parts = re.split(r"(\{[^}]+\})", template)
    
    """
    #parts = re.split(r"(\{[^}]+\})", "/projects/{id}/repository/commits/{sha}")
    得到：
    [
    "/projects/",
    "{id}",
    "/repository/commits/",
    "{sha}",
    ""
]
    """
    out = ""
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            if part in _LITERAL_PLACEHOLDERS:
                out += re.escape(part)
                """
                `part = "{id}"` ✅ 在 `_LITERAL_PLACEHOLDERS`
                    → `re.escape("{id}")` → `\{id\}`
                    `out = "/projects/\{id\}"`
                """
            else:
                # 分支名、文件名、标签名保持原值，按任意一段匹配
                out += r"[^/]+"
        else:
            out += re.escape(part)
    return re.compile(f"^{out}$")
    """
    `out = "^/projects/\{id\}/repository/commits/\{sha\}$"`
    """


# 分母只取「当前版本还可达」的端点。已移除的（removed_in 非空）不参与匹配，
# 于是谁再调它们会落进 out_of_catalog——正好提示「这条路由已经没了」。
ACTIVE: list[Endpoint] = [ep for ep in CATALOG if ep.active]
REMOVED: list[Endpoint] = [ep for ep in CATALOG if not ep.active]


class Coverage:
    """一次会话内累积的端点命中情况。"""

    def __init__(self) -> None:
        self._lock = threading.RLock() #**可重入锁 RLock**（对比普通 Lock：同一个线程可以多次 `with self._lock` 而不死锁，适合多层函数都要上锁的场景）
        self.hits: dict[str, int] = {}  #`{ep.key: 调用次数}`，已经匹配上登记接口的计数
        self.unknown: dict[str, int] = {}  #`{请求描述: 调用次数}`，没有匹配到登记接口的计数
        self._regex: list[tuple[Endpoint, re.Pattern[str]]] = [
            (ep, _template_regex(ep.template)) for ep in ACTIVE
        ]  #初始化一次性预编译，`ACTIVE` 是启用的接口清单（你的 CATALOG 子集），每个端点提前生成路由正则，**避免每次 record 时重复编译正则，提升性能**

    # ------------------------------------------------------------ 采集
    def record(self, method: str, path: str) -> str | None:
        """登记一次调用，返回命中的端点 key；没命中返回 None。"""
        norm = normalize_path(path)
        method = method.upper()
        with self._lock:
            for ep, pattern in self._regex:
                if ep.method == method and pattern.match(norm):
                    key = ep.key
                    self.hits[key] = self.hits.get(key, 0) + 1
                    return key
            self.unknown[f"{method} {norm}"] = self.unknown.get(f"{method} {norm}", 0) + 1
            return None

    def merge_hits(self, hits: dict[str, int], unknown: dict[str, int] | None = None) -> None:
        """合并另一个进程的采集结果。

        xdist 并行时每个 worker 只看到自己跑过的那部分用例，
        覆盖率必须在主进程汇总，否则会低得离谱——
        表现为「明明跑了很多接口，报告上只有 20%」。
        """
        with self._lock:
            for k, v in hits.items():
                self.hits[k] = self.hits.get(k, 0) + v
            for k, v in (unknown or {}).items():
                self.unknown[k] = self.unknown.get(k, 0) + v

    # ------------------------------------------------------------ 统计
    @property
    def total(self) -> int:
        return len(ACTIVE)

    @property
    def covered(self) -> int:
        # 只数分母内的命中：命中了已移除端点不算覆盖
        active_keys = {ep.key for ep in ACTIVE}
        return len([k for k in self.hits if k in active_keys])

    @property
    def rate(self) -> float:
        return self.covered / self.total if self.total else 0.0

    def covered_endpoints(self) -> list[Endpoint]:
        keys = set(self.hits)
        return [ep for ep in ACTIVE if ep.key in keys]

    def missing_endpoints(self) -> list[Endpoint]:
        keys = set(self.hits)
        return [ep for ep in ACTIVE if ep.key not in keys]

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "covered": self.covered,
            "rate": round(self.rate, 4),
            "covered_endpoints": {k: v for k, v in sorted(self.hits.items())},
            "missing_endpoints": [ep.key for ep in self.missing_endpoints()],
            "out_of_catalog": dict(sorted(self.unknown.items())),
            "removed_endpoints": [
                {"key": ep.key, "removed_in": ep.removed_in, "note": ep.note}
                for ep in REMOVED
            ],
        }

    # ------------------------------------------------------------ 呈现
    def summary_lines(self) -> list[str]:
        lines = [
            f"接口覆盖率 {self.covered}/{self.total} = {self.rate:.1%}"
            f"（目录端点 {self.total}，本次调用过 {self.covered}）",
            f"目录外调用 {len(self.unknown)} 类"
            + ("" if not self.unknown else "：" + "、".join(list(self.unknown)[:5])),
        ]
        if REMOVED:
            lines.append(
                f"已移除端点 {len(REMOVED)} 条（不计入分母）："
                + "、".join(f"{ep.key}→{ep.note}" for ep in REMOVED)
            )
        return lines

    def markdown(self) -> str:
        """按分组输出表格，未覆盖的端点显式列出——这是改进清单。"""
        from gqa.api.catalog import by_group

        lines = [
            "# GitLab CE 接口覆盖率",
            "",
            f"- 目录端点总数：**{self.total}**",
            f"- 本次会话调用过：**{self.covered}**（{self.rate:.1%}）",
            f"- 未覆盖：**{self.total - self.covered}**",
            "",
            "## 按分组",
            "",
            "| 分组 | 覆盖 | 端点数 | 覆盖率 |",
            "| --- | --- | --- | --- |",
        ]
        for group, eps in by_group().items():
            hit = sum(1 for ep in eps if ep.key in self.hits)
            lines.append(f"| {group} | {hit} | {len(eps)} | {hit / len(eps):.0%} |")

        lines += ["", "## 已覆盖端点（调用次数）", "", "| 方法 | 端点 | 次数 | 说明 |", "| --- | --- | --- | --- |"]
        hits = {k: v for k, v in sorted(self.hits.items())}
        by_key = {ep.key: ep for ep in CATALOG}
        for key, count in hits.items():
            ep = by_key.get(key)
            if ep is None:
                continue
            lines.append(f"| {ep.method} | `{ep.template}` | {count} | {ep.name} |")

        missing = self.missing_endpoints()
        if missing:
            lines += ["", "## 未覆盖端点（改进清单）", "",
                      "| 方法 | 端点 | 说明 | 需管理员 |", "| --- | --- | --- | --- |"]
            for ep in missing:
                lines.append(f"| {ep.method} | `{ep.template}` | {ep.name} | "
                             f"{'是' if ep.admin else '否'} |")

        if self.unknown:
            lines += ["", "## 目录外调用", "",
                      "以下调用没能在目录里找到归属——要么补进 catalog.py，"
                      "要么说明用例里混进了不该有的路径。", "",
                      "| 调用 | 次数 |", "| --- | --- |"]
            for key, count in sorted(self.unknown.items()):
                lines.append(f"| `{key}` | {count} |")
        return "\n".join(lines)


_COVERAGE = Coverage()   # 模块加载的时候，**一次性创建唯一的 Coverage 实例（单例）**。
#注意：因为内部已经用了 `RLock`，多线程调用 `record_call` 是安全的。

def record_call(method: str, path: str) -> str | None:
    """供 client 埋点。"""
    return _COVERAGE.record(method, path)


def current() -> Coverage:
    return _COVERAGE   #对外获取这个全局采集器实例：
"""
模块初始化 → _COVERAGE = Coverage() （预编译全部正则）
GitLabClient 请求完成 → record_call(method, path)
    → _COVERAGE.record()
        → normalize_path()
        → 遍历 _regex 匹配路由
        → 更新 hits / unknown
session 结束钩子：
    cov = current()
    拿到 cov.rate / cov.missing_endpoints() 输出报告
xdist: 每个worker各自的 _COVERAGE 采集，跑完把 hits+unknown 传给主进程 merge
"""