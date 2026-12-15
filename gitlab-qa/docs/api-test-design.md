# gitlab-qa 接口测试设计（企业级）

> 适用对象：`gitlab-qa/tests/api/` 下全部用例，以及新增接口用例的开发者。
> 基线版本：GitLab CE **19.0.1**（契约锁 `docs/openapi.lock.json`）。
> 配套阅读：根 `README.md`（框架总览）、`README.md` 第 12 节（契约两层校验）、
> `tests/api/README.md`（分层速查）、`docs/test_case_inventory.html`（逐条用例清单）。

---

## 1. 设计目标

接口测试的价值不是「把接口都调一遍」，而是**让绿灯值得信、让红灯能定位**。
这个工程用五条标准约束设计，每条都能在代码或流水线里找到对应实现：

| 目标 | 含义 | 落地方式 |
|---|---|---|
| **可定位** | 红了能直接看出是哪个接口、哪一步、期望什么 | 断言库统一携带 `HTTP 状态 · URL · 耗时 · 响应体`；Allure 里按业务特性分组 |
| **可重复** | 同一个提交跑 10 次结论一致 | 数据工厂 run-scoped 前缀 + 创建即登记；不依赖执行顺序；并发用例显式标注 `xfail(strict=False)` |
| **可解释** | 每条用例说得出「守什么、为什么」 | 模块设计说明 + 用例 docstring + allure story/severity；清单里逐条展示 |
| **可演进** | 加接口、加场景不用改框架 | 分层目录 + marker 调度 + YAML 矩阵 + 数据工厂；新增用例只写用例本身 |
| **可门禁** | 规范和质量由流水线守，不靠自觉 | `tests/unit/test_api_standards.py` 规范门禁 + 契约锁 + 分层 job |

**一条合格的接口用例，必须同时满足：**

1. 只验证一个明确的行为（一个 story），参数化只用于「同一条规则的多个输入」；
2. 前置数据由夹具/数据工厂创建，用例结束自动回收，不依赖上一条用例的残留；
3. 状态码**精确断言**（201 就是 201，不用 `2xx` 兜底；错误不用 `4xx` 兜底）；
4. 失败消息包含接口与期望值，读报告不需要翻控制台；
5. 有 docstring、allure 四件套（epic/feature/story/severity）、正确的 marker；
6. 缺环境/缺凭据时 `skip` 并写明原因，绝不降级成 `pass`。

---

## 2. 分层模型：按「风险类型」分，不按接口模块分

同一个端点会在多层出现，但**每层问的问题不同**，断言也不同。比如 `GET /projects`：

- `functional`：返回的字段和值对不对；
- `contract`：响应结构是否符合官方 OpenAPI；
- `reliability`：翻页是否不重不漏、并发下是否稳定。

| 层 | 目录 | 回答的问题 | marker | 模块 / 函数 / 可执行 | 失败含义 |
|---|---|---|---|---|---|
| **鉴权** | `tests/api/auth/` | 凭据生命周期与拒绝语义对不对 | `auth` | 2 / 27 / 27 | Token/OAuth/会话逻辑破损，或拒绝得不够准确 |
| **功能** | `tests/api/functional/` | 单个资源的 CRUD、字段、权限、列表行为对不对 | `functional` | 18 / 125 / 146 | 定位到具体资源与操作 |
| **契约** | `tests/api/contract/` | 响应结构、错误体形状、请求语义是否符合承诺 | `contract` | 3 / 19 / 30 | 上游改字段/改协议，属于兼容性破坏 |
| **可靠性** | `tests/api/reliability/` | 幂等、并发、分页完整性、状态机、边界值 | `reliability` | 5 / 50 / 108 | 数据一致性/并发缺陷，往往只在特定时序出现 |
| **数据驱动** | `tests/api/data/` | YAML 矩阵里的输入校验、命名、查询参数 | `data` | 1 / 3 / 56 | 矩阵数据或校验规则错误 |
| **平台** | `tests/api/platform/` | 版本、metadata、实例设置等平台级端点 | `platform` | 1 / 4 / 4 | 环境/版本信息不可信，或管理员端点行为异常 |

> 快照：**30 个模块 / 228 个测试函数 / 371 条可执行用例**（2026-12-14，`pytest --collect-only` 实数）。
> 统计口径见第 12 节，数字由工具生成，不手抄。

**调度示例**（marker 已在 `pyproject.toml` 注册，`--strict-markers` 生效）：

```bash
pytest tests/api -m auth            # 只跑鉴权层
pytest tests/api -m reliability     # 只跑可靠性层
pytest tests/api -m "functional and not destructive"   # 只读功能用例
pytest tests/api/reliability        # 按目录跑（与 marker 等价）
```

**为什么不用「一个接口一个文件」**：接口数量 1100+，按接口铺文件会得到几百个
三行用例，既看不出风险分布，也无法按风险类型做门禁。按层分目录后，
「这轮改动了并发逻辑，该跑 reliability」这种决策才有落点。

---

## 3. 目录与职责

```text
tests/api/
├── conftest.py                 # 鉴权/OAuth 夹具；API 层专属前置条件
├── README.md                   # 分层速查（命令、夹具、断言入口）
├── auth/
│   ├── test_auth.py            # 401/403 分界、匿名、Token 身份
│   └── test_auth_state_machine.py  # 登录→过期→续期→登出（含 OAuth）
├── functional/
│   ├── test_projects.py  test_projects_advanced.py  test_groups_advanced.py
│   ├── test_issues.py  test_labels.py  test_milestones.py  test_notes.py
│   ├── test_merge_requests.py  test_members.py  test_repository.py
│   ├── test_badges.py  test_hooks.py  test_wikis.py  test_releases.py
│   ├── test_ci_variables.py  test_award_emoji.py
│   └── test_namespaces_search.py  test_users.py
├── contract/
│   ├── test_contract.py        # 官方 OpenAPI 两层校验 + 版本锁
│   ├── test_error_semantics.py # 错误体形状与状态码语义
│   └── test_request_semantics.py   # 方法/编码/畸形 JSON 等原始请求语义
├── reliability/
│   ├── test_idempotency.py     # 重复删除/重复写/并发创建
│   ├── test_state_transitions.py   # 议题/里程碑/MR/项目状态机
│   ├── test_boundaries.py      # 长度/枚举/日期边界（接受→回查逐字相等）
│   ├── test_pagination.py      # per_page、翻页不重不漏、越界页
│   └── test_pagination_scoped.py   # 造数据证明「不遗漏」+ 扫描中插入
├── data/test_data_driven.py    # 装载 tests/data/api/*.yaml（56 条矩阵）
└── platform/test_system.py     # /version /metadata /application/settings
```

**conftest 分三层，职责不混：**

| 文件 | 放什么 | 判断标准 |
|---|---|---|
| `gitlab-qa/conftest.py` | 环境、客户端、数据工厂、Allure、收集期守卫 | 换个被测系统仍然成立 |
| `tests/conftest.py` | 业务层夹具（`a_project` / `an_open_issue`）、YAML 注入钩子、UI 登录态 | 只对 GitLab 业务成立 |
| `tests/api/conftest.py` | 鉴权/OAuth 等**重量级副作用**夹具 | 只有接口层需要，且会造令牌/应用 |

---

## 4. 用例规范

### 4.1 命名与结构

- 文件：`test_<资源或主题>.py`，放在对应层目录下；
- 函数：`test_<动作>_<预期>`，全小写 + 下划线（规范门禁用正则强制）；
- 结构：**Arrange → Act → Assert**，每段用中文 `allure.step` 标注；
- 参数化：只用于同一条规则的多组输入，`ids` 必须可读（如 `per_page=1`）。

```python
@pytest.fixture(scope="module")
def emoji_scope(gl, settings) -> dict:
    """共用：一个项目 + 一个议题 + 一条评论。用例只读不冲突。"""
    ...

@allure.epic("GitLab API")
@allure.feature("表情奖励")
@allure.story("议题 emoji CRUD")
@allure.severity(allure.severity_level.BLOCKER)
def test_issue_emoji_crud_roundtrip(emoji_scope, gl):
    """发 → 查 → 删 → 消失，每步的 id 都取自上一步的返回。"""
    with allure.step("创建 emoji"):
        created = gl.client.post(...).json_data
    ...
```

### 4.2 docstring：写给「半年后接手的人」

docstring 不是复述函数名，而是回答三件事：**守什么、期望值从哪来、失败意味着什么**。
它会被 `tools/export_case_inventory.py` 抽进用例清单的「设计说明」列，
是评审时唯一能看到的「为什么」。

- 模块 docstring ≥ 60 字：本组用例的边界、实测依据、已知缺陷；
- 用例 docstring ≥ 8 字（规范门禁下限），建议 1–3 句；
- 期望值来自**实测探针**时，写清版本与探测结论，例如：
  `"""实测 19.0.1：重复同 emoji 返回 404 而非 409，猜 409 会假红。"""`

### 4.3 Allure 元数据

| 装饰器 | 取值约定 |
|---|---|
| `epic` | `GitLab API`（功能/可靠性/鉴权）或 `契约`（契约层） |
| `feature` | 业务域：项目/议题/标签/分页/鉴权状态机…… |
| `story` | 这条用例的意图（一句话，可作为报告标题） |
| `severity` | `BLOCKER`=核心链路或契约基准；`CRITICAL`=主要功能/安全语义；`NORMAL`=常规；`MINOR`=边缘 |

规范门禁强制四件套齐全：报告才能按业务域聚合、按优先级筛选，
`allure/categories.json` 的缺陷归类也依赖这些字段。

### 4.4 marker

| marker | 用途 | 门禁位置 |
|---|---|---|
| `api` + `regression` | 接口层基线标记 | 所有接口模块 |
| `auth` / `functional` / `contract` / `reliability` / `data` / `platform` | 分层调度 | 目录对应，规范门禁校验 |
| `destructive` | 会写数据；prod 环境收集期自动 skip | 根 conftest |
| `requires_token` | 缺 Token 时 skip（不是 401） | 根 conftest |
| `cases(file)` | 从 YAML 注入参数化矩阵 | `tests/conftest.py` 钩子 |
| `flaky` | 已知抖动，允许有限重试并上报 Allure | `pytest-rerunfailures` |
| `slow` | 仅夜间跑 | 定时流水线 |

新增 marker 必须先在 `pyproject.toml` 注册，否则 `--strict-markers` 直接报错——
这是刻意的：**打了标签却没生效**比不打更危险。

### 4.5 断言纪律

| 禁止 | 原因 | 正确做法 |
|---|---|---|
| `assert resp.status < 500` | 500 之外的 4xx 也可能语义错误 | 精确状态码；确有多种合法行为时用集合并写注释 |
| `assert resp.status in (200, 400)` | 「两种结果都算过」= 没断言 | 按实测收敛成单一值；版本差异用 `xfail` 固化 |
| 只看创建响应，不回查 | 回显可能是服务端伪造的 | 创建后 `GET` 回查，值必须逐字相等 |
| 直接 `requests.get` | 绕过重试/限流/日志/契约覆盖率 | 用 `gl` / `anon_client` / `member_client` |
| 手写 JSON Schema | 与官方契约冲突时无法判断谁对 | 用 `gqa.contract.assert_response_contract` |
| 错误消息整句 hardcode | 措辞变化导致假红 | 用稳定片段（如 `already been taken`） |

---

## 5. 夹具与数据策略

### 5.1 夹具目录

| 夹具 | 作用域 | 用途 |
|---|---|---|
| `settings` | session | 环境配置（URL/Token/超时/性能阈值） |
| `gl` | session | 管理员身份的资源门面（`GitLab`） |
| `anon_client` | session | 无 Token 客户端，验证「该拒绝的会被拒绝」 |
| `member_client` | session | 第二身份；缺 `GITLAB_MEMBER_TOKEN` 时 skip |
| `data_factory` | function | 数据工厂；用例结束统一回收并贴清理记录 |
| `a_project` | function | 已创建的项目（`ProjectEntity`），用完即删 |
| `an_open_issue` | function | 项目下的 opened 议题 |
| `token_factory` | function | PAT 造/查/销，结束回收 |
| `web_session` | function | HTTP 层浏览器会话（登录/登出语义） |
| `oauth_flow` / `oauth_app` / `oauth_token` | session/function | OAuth 授权码流程；缺管理员密码时 skip |
| `perf_thresholds` | function | 性能门禁阈值（仅 perf 层） |

### 5.2 数据工厂的三条硬规则

1. **run-scoped 前缀**：每次运行 `qa-auto-<随机>`，多人/多轮并行不撞名；
2. **创建即登记**：`project/issue/label/milestone/note/branch/tag/snippet/group`
   全部进 ledger，`cleanup()` 按「评论→标签/里程碑→议题→分支→项目→群组」倒序回收；
3. **残留要留证**：清理失败写进 Allure 附件（`[残留] ...`），
   而不是静默吞掉——污染的下游比一次失败更贵。

**模块级夹具是受控例外**：像 `emoji_scope` / `var_scope` 这样「一个项目 + 一批只读子资源」
的场景，为了不让每条参数化用例都重建带 README 的项目，允许 `scope="module"`，
但必须在 docstring 写明「共用什么、为什么只读不冲突、如何隔离」。

**禁止**：用例之间传递资源 id、依赖执行顺序、共享可变状态。
`pytest -n 4 --dist loadscope` 会按模块分发，顺序依赖在 CI 上必然暴露。

---

## 6. 断言层：`src/gqa/api/assertions.py`

判定逻辑只写一份。用例里的 `assert` 应该是**业务语义**，
而「状态码对不对、错误体是否可解析、分页头是否自洽」由断言库统一回答。

| 函数 | 守什么 |
|---|---|
| `assert_status(resp, expect, note="")` | 状态码落在预期集合；失败带 URL/响应体 |
| `assert_ok(resp, expect=200)` | 成功响应默认 200；创建类显式传 201 |
| `assert_error(resp, status, contains=None)` | 精确失败码 + 错误体信封 + 稳定片段；返回错误文本 |
| `assert_error_envelope(body)` | 必须是 JSON 对象、有 `message`/`error`、非空、无堆栈泄露 |
| `error_text(body)` | 把字符串/嵌套字段/OAuth 错误压成可读文本 |
| `assert_no_internal_leak(body)` | 递归扫描 backtrace、`.rb:行号`、`/var/opt/gitlab` |
| `assert_id(value)` | 正整数 id（字符串 id 会让缓存键/路由悄悄走样） |
| `assert_non_empty_str(value, field)` | 必填文本非空白 |
| `assert_iso8601(value)` | ISO 8601 且带时区（本地化时间会让客户端解析失败） |
| `assert_list_body(resp, allow_empty=True)` | 列表端点必须返回数组 |
| `assert_unique(rows, key="id")` | 翻页/合并结果不重复 |
| `assert_sorted(rows, key, descending=True)` | 排序承诺成立，缺字段直接失败 |
| `assert_pagination_headers(headers, per_page=None, page=1)` | 六条分页判据（见 8.2） |
| `assert_effect_once(first, second)` | 重复请求只能是 2xx 或明确 4xx，不能 5xx |
| `describe(resp)` | 一行式响应摘要，供自定义失败消息复用 |

**三条使用规则：**

1. 能精确就精确：`assert_error(resp, 404)` 而不是 `assert resp.status in (404, 400)`；
2. 片段选稳定部分：`contains="already exists"`，不要整句；
3. 断言库自身有 **43 条单元测试**（`tests/unit/test_api_assertions.py`），
   每个分支都验证「异常值必须抛错」——断言库不会变成永远为真的摆设。

```python
from gqa.api.assertions import assert_error, assert_id

resp = gl.client.post(f"/projects/{pid}/labels", json_body={"name": name})
text = assert_error(resp, 409, "already exists")   # 失败时消息自带 URL/响应体
```

---

## 7. 契约策略：只有一套 Schema

- **来源唯一**：GitLab 官方 OpenAPI（`docs/openapi_v2_19.0.1.yaml` →
  `docs/openapi-upstream.json` → 加受评审补丁 → 运行时 JSON）。
  版本锁 `docs/openapi.lock.json` 固定原文哈希、补丁哈希、运行时哈希与规范指纹，
  CI 从原文重算补丁并要求逐字节一致。官方文档自身写错的字段在**入库前**修正，
  运行时零豁免、零缺口；补丁只改实测命中的 5 个可空字段的 `type`。
- **两层校验**：第一层 `assert_response_contract`（不可跳过，破坏即阻断）；
  第二层 `parse` + `require` 做业务值断言。失败分别归类为 `[CONTRACT BREACH]`
  和 `[BUSINESS BUG]`。
- **没有手写 schema**：`src/gqa/contracts.py` / `src/gqa/models.py` 已删除；
  官方漏收的端点不做结构校验（没有官方契约就不假装有）。
- **覆盖率分开统计**：`called`（发过请求）与 `validated`（做过基准校验）分开，
  调用过 ≠ 校验过。

细节见根 `README.md` 第 12 节。

---

## 8. 可靠性设计

### 8.1 幂等与并发

| 场景 | 判据 | 已知缺陷处理 |
|---|---|---|
| 重复删除标签/里程碑/议题/评论/分支 | 第二次必须 404（项目是 400「已标记删除」） | 项目差异写进用例注释 |
| 重复 PUT 同一资源 | 资源数不增加、字段不被改乱 | — |
| 重复 close | 状态保持 closed，不能 500 | — |
| 并发创建同名标签 | 只允许一个 201，其余 4xx | 实测出现 500 → `xfail(strict=False)` |
| 并发创建同名里程碑 | 落库只允许一条 | 实测 TOCTOU 落库 2 条 → `xfail(strict=False)` |

竞态类 `xfail` 用 `strict=False` 是刻意的：**「这轮没复现」不该让构建随机红**。
用例保留在套件里持续观察：复现时显示 XFAIL，未复现（通过）时显示 XPASS，
两种结果都会留在报告里供复核。

### 8.2 分页完整性

`assert_pagination_headers` 的六条判据：

1. `X-Total` / `X-Total-Pages` / `X-Per-Page` / `X-Page` / `X-Next-Page` 齐全；
2. 数值头可解析；
3. `X-Per-Page` 与请求一致（服务端不能偷偷改页宽）；
4. `X-Page` 回显当前页；
5. `X-Total-Pages == ceil(X-Total / X-Per-Page)`；
6. 非末页 `X-Next-Page == X-Page + 1`，末页必须为空。

「返回条数 ≤ per_page」不作为判据：数据不足一页时它恒真，服务端忽略 per_page
也发现不了。跨页扫描由 `gqa.api.paging.scan` + `assert_scan_integrity` 负责，
`tools/paging_mutation_check.py` 会注入 5 种服务端缺陷验证用例真的抓得住。

### 8.3 状态机与边界

- 合法回路与**终态**都要测：merged 之后 close/reopen 允许 200，但 state 必须仍是 merged；
- 非法事件允许 4xx 拒绝或 200 忽略，**但不许改状态**；
- 边界不猜「服务端应该拒绝」：接受 → 回查逐字相等；拒绝 → 4xx 且消息指向字段
  （`gqa.api.verdict`）。非法日期、全角空格等实测缺陷用 `xfail(strict=True)` 固化，
  上游修复后 XPASS 变红，倒逼去掉标记。

### 8.4 不稳定治理

- 不做全局失败重跑：偶现失败是信号，重跑成绿等于消灭信号；
- 只有显式 `@pytest.mark.flaky` 才重试，次数与结果进 Allure 与 `artifacts/flake/reruns.jsonl`；
- 隔离区 `flake/quarantine.json` 必须写原因和期限，到期自动恢复执行；
  `python tools/flake.py --check-quarantine` 在每次流水线检查（缺原因/过期/超限都红）。

---

## 9. 数据驱动矩阵

`tests/data/api/*.yaml`（校验 14 / 命名 19 / 查询参数 23，共 56 条）由
`@pytest.mark.cases("validation.yaml")` 注入，用例函数只写执行与断言。

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 文件内唯一，成为 pytest 参数 id |
| `desc` | 是 | 这条矩阵验证什么 |
| `method` / `path` | 是 | path 必须以 `/` 开头；支持 `{uniq}`、`{pid}` 占位符 |
| `params` / `body` | 否 | 查询参数 / JSON 体 |
| `expect` | 是 | 期望状态码元组；**不允许多种结果都通过**的自欺写法 |
| `expect_msg` | 否 | 错误文本稳定片段（子串匹配） |
| `skip` | 否 | 跳过理由（写清为什么这条在目标实例上不适用） |
| `cleanup` | 否 | 需要回收的资源类型（branch/tag/project/issue/label/milestone） |

加载器在**收集阶段**严格校验：未知字段、缺必填、GET 带 body、路径不以 `/` 开头、
未知占位符、id 重复都会直接抛错——数据写坏会让整轮跑不起来，而不是静默少跑。
`tests/test_case_data.py` 另有 25 条自检锁住这些行为。

新增矩阵：在 `tests/data/api/` 加文件 → 在 `tests/api/data/test_data_driven.py`
加一个 `@pytest.mark.cases("<file>.yaml")` 的 `(case)` 用例 → 重跑清单工具。

---

## 10. 失败归因与报告

| 现象 | 归因 | 证据位置 |
|---|---|---|
| `[CONTRACT BREACH]` | 上游改结构/字段类型，或官方规范与实例不一致 | Allure「契约基准校验结果」+ `artifacts/coverage/contract_coverage.*` |
| `[BUSINESS BUG]` | 业务值/行为不符 | 用例失败消息（含 URL/状态/响应体） |
| 401/403/404 语义错误 | 鉴权或错误语义层缺陷 | `test_error_semantics` |
| 5xx / 超时 | 环境或服务端稳定性 | `gl` 请求日志附件（失败自动贴） |
| 清理残留 | 数据污染 | 「数据清理记录」附件（`[残留] ...`） |
| 重试后通过 | 抖动候选 | 「重试记录」附件 + `artifacts/flake/reruns.jsonl` |

失败消息统一格式：`期望 X，实际 Y；HTTP 状态 · URL · 耗时 · 响应体`。
请求日志、OAuth 轨迹、清理明细、契约覆盖率快照都会自动进 Allure——
**失败必有证据**，不要求人复现。

---

## 11. CI 门禁

```text
unit（每次提交，<2 分钟）
  ├─ python tools/contract_lock.py --verify --expect-version 19.0.1
  └─ pytest tests/unit          # 94 条：断言库 43 + 规范门禁 8 + 框架自检
quarantine（每次提交）
  └─ python tools/flake.py --check-quarantine --verify-nodeids
smoke（每次提交/PR，只读）
  └─ pytest tests/unit tests/smoke \
            tests/api/contract/test_contract.py \
            tests/api/reliability/test_pagination.py -m "not destructive"
regression:api（主干/MR/手动）
  └─ pytest tests/api -q -n 4 --dist loadscope
regression:ui / regression:e2e（主干/MR）
perf / security / flake（夜间或手动）
report（汇总唯一一份 Allure）
```

- **规范不进人脑，进 unit**：`test_api_standards.py` 检查分层目录、模块说明、
  allure 四件套、docstring、marker 注册、禁止裸 `requests`/`jsonschema`、
  禁止硬编码本机地址、`sleep` 白名单、skip 必须带原因、`requires_token` 覆盖。
- **契约锁不进业务 job**：unit 第一步校验契约文件哈希，换规范必须人工评审；
- **报告失败不阻断**（`allow_failure`），但用例失败一定阻断——
  报告是展示层，不能替产品缺陷背锅。

GitHub Actions（仓库根 `.github/workflows/ci.yml`，`working-directory: gitlab-qa`）
与 GitLab CI 保持同一套分层；
根 `.gitlab-ci.yml` 是 monorepo 的实际门禁。

---

## 12. 度量与对账

| 指标 | 当前值 | 生成方式 |
|---|---|---|
| 接口模块 / 测试函数 / 可执行用例 | 30 / 228 / **371** | `pytest tests/api --collect-only -q` |
| 分层分布 | auth 27 / functional 146 / contract 30 / reliability 108 / data 56 / platform 4 | 按目录收集 |
| 框架自检 | **94** 条（断言库 43 + 规范 8 + 框架/契约/YAML 自检） | `pytest tests/unit` |
| 接口目录覆盖率 | 86 个手工目录端点 | `artifacts/coverage/api_coverage.md` |
| 官方契约覆盖率 | 762 个可校验操作 | `artifacts/coverage/contract_coverage.md` |
| 已知缺陷 | 5 个 xfail 用例函数 / 13 条可执行 xfail（含 2 条竞态，strict=False） | 用例清单「已知缺陷」面板 |

**对账工具**（数字不手抄）：

```bash
python tools/export_case_inventory.py   # AST + 实收集 + YAML 三源对账 → docs/test_case_inventory.html
python tools/export_api_doc.py          # 官方 OpenAPI + QA 覆盖标记 → docs/gitlab_ce_api_doc.html
python tools/paging_mutation_check.py   # 注入分页缺陷，验证用例检测力
python tools/auth_mutation_check.py     # 注入鉴权缺陷，验证断言不是摆设
```

用例增删后必须重跑清单工具；CI 的 unit job 会同时跑规范门禁，
`test_api_standards.py` 的失败信息会直接指出「哪个文件、哪条规则、怎么改」。

---

## 13. 新增一条接口用例：检查清单

```text
1. 选层：这个问题属于 auth / functional / contract / reliability / data / platform？
2. 选数据：能复用 a_project 吗？需要新资源就在 data_factory 加工厂方法（登记回收）。
3. 写用例：AAA 结构 + 中文 step；状态码精确；失败消息带期望值。
4. 补元数据：module docstring 说明本组边界；四件套 + 正确 marker + docstring。
5. 本地验证：pytest <文件> -q；再跑 pytest tests/unit -q（规范门禁）。
6. 实测校准：期望值先用探针打真实实例，不猜；发现产品缺陷用 xfail 并写证据。
7. 重生成文档：export_case_inventory.py / export_api_doc.py。
8. 提交：中文 conventional commit；推三个远端；等 CI 全绿。
```

模板：

```python
"""<业务域>：<这组用例守什么>。

期望值来自 GitLab 19.0.1 实测：
  · <实测结论 1>
  · <实测结论 2>
"""

from __future__ import annotations

import allure
import pytest

from gqa.api.assertions import assert_error, assert_id

pytestmark = [
    pytest.mark.api,
    pytest.mark.regression,
    pytest.mark.functional,
    pytest.mark.destructive,
    pytest.mark.requires_token,
]


@allure.epic("GitLab API")
@allure.feature("<业务域>")
@allure.story("<一句话意图>")
@allure.severity(allure.severity_level.NORMAL)
def test_<动作>_<预期>(data_factory, gl, a_project):
    """<守什么；失败意味着什么>。"""
    with allure.step("准备数据"):
        resource = data_factory.<factory>(a_project.id)

    with allure.step("执行"):
        resp = gl.<resource>.<action>(a_project.id, resource["id"])

    with allure.step("断言"):
        assert_id(resp.json_data["id"])
        assert_error(resp, 404, "<稳定片段>")
```

---

## 14. 反模式清单

| 反模式 | 后果 | 正确做法 |
|---|---|---|
| `assert resp.status in (200, 400)` | 永远不会红，等于没测 | 实测收敛成单一值；版本差异用 xfail |
| 只断言状态码 | 服务端返回 200 + 空对象也能过 | 回查关键字段/值 |
| 相信创建响应 | 回显可能是伪造/默认值 | 创建后 GET 回查 |
| 用例间共享数据 | `-n 4` 下随机失败，无法复现 | 每例独立创建，工厂回收 |
| `time.sleep(3)` | 慢且仍可能抖 | `gqa.utils.wait.wait_until` 轮询 |
| 直接 `requests` | 绕过重试/限流/日志/契约埋点 | `gl` / `anon_client` |
| 手写 schema | 与官方契约冲突时无法裁决 | `assert_response_contract` |
| 硬编码 `http://localhost:8929` | CI 打错实例 | `settings.base_url` |
| 错误消息整句断言 | 措辞变化假红 | 稳定片段 |
| 重复资源固定名 | 并发/重跑撞名 | 数据工厂唯一前缀 |
| 测试实现细节（内部字段顺序等） | 重构即红，价值低 | 只测承诺的行为 |
| 缺 Token 时用例 401 失败 | 被误判为产品缺陷 | `requires_token` → skip |

---

## 15. 规范治理

规范由 `tests/unit/test_api_standards.py` 强制执行（不连实例，<1 秒）：

| 检查 | 对应规则 |
|---|---|
| `test_api_tests_live_in_layer_packages` | 目录即分层，禁止平铺/未登记层 |
| `test_every_module_has_design_note_and_layer_marker` | 模块 docstring ≥ 60 字；api/regression/层 marker；marker 已注册 |
| `test_every_case_has_metadata_and_intent` | docstring、allure 四件套、命名、同模块不重名 |
| `test_no_direct_http_or_schema_dependency` | 禁止直接 import `requests` / `jsonschema` |
| `test_no_hardcoded_local_target` | 禁止硬编码 localhost/127.0.0.1 |
| `test_sleep_is_registered_with_reason` | `time.sleep` 只在白名单文件、且登记了原因 |
| `test_skip_and_fail_carry_a_reason` | skip/fail 必须带原因 |
| `test_token_cases_are_marked_requires_token` | 用 Token 类夹具必须打 `requires_token` |

**扩展方式：**

- 新增一层：建目录 → 在 `pyproject.toml` 注册 marker → 更新
  `test_api_standards.py` 的 `LAYERS` → 在本文件第 2 节补一行；
- 新增允许的 `sleep`：在 `ALLOWED_SLEEP` 写文件 + **为什么必须睡**；
  能用轮询解决的不要加；
- 调整某条规范：不允许「关掉检查」。改契约判据必须走
  `docs/openapi-patches.json` 的评审流程（原文 + 补丁 + 哈希三重锁），
  改测试判据则在本文件与测试注释里写明实测依据。

**评审时只看三件事**：这条用例守的行为是否明确、期望值是否有实测依据、
失败时能否定位。其余交给门禁。
