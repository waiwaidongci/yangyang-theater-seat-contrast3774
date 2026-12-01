# 巡演座位分区对比

巡演团队的三人声场联调组的纯后端工作流。卸车后按座区登记语音清晰度，前沿、中场、后沿和侧楼层各有缺席测点。原表以任意基准区比较，基线一换差值命名就错，房间衰减对后区的作用又被主效应掩盖。交接 Helmert 座区对比、混响交互项、各区与前序座区的平均差和稀疏测点复核名单。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18276/healthz
curl --fail http://127.0.0.1:18276/api/workflow
```

直接访问 API 使用端口 19276，通过网关使用 18276，PostgreSQL 映射至 17776。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `tour-venue-speech-v25.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-theater-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |
| contractor | 仅通过 `/api/tables` 领取/回读保密分组后的座区清晰度表；不能读取原始观测、运行拟合或发布清单 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/seat-speech-probes` 定位 `tour-venue-speech-v25.csv`。自有批次通过 `POST /api/seat-speech-probes` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Helmert 对比编码 指标 `supported_zone_share`。门槛为 ≥ 0.8，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18276/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-theater-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/seating-contrasts` 发布巡演座位分区对比的交接结果，主字段为 `zone_mean_gap_db`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,zone_mean_gap_db` 选择交付字段。
按 `seat_zone` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 承包商领表与保密分组

审批通过后，承包商通过独立的领表通道取得座区清晰度结果；该通道实现了任务交接中的差值口径、保密点数线、分组合并和发号规则。契约同时发布在 `GET /api/workflow` 的 `table_issuance` 段。

**差值口径（与原拟合一致）。** 对同一已获批运行的原混响基准（`diagnostics.baseline_decay_seconds`，即批次衰减中位数中心化点）拟合值 `F_z`，定义座区差值

```
gap_z = F_z - 等权均值(F_front, F_center, F_rear, F_balcony)
```

因此 `Σ gap_z = 0`。领表请求按申请分组 `G` 报组内等权均值 `mean(gap_z, z∈G)`，字段为 `groups[].mean_gap_db`。该口径不再依赖任意基准区命名，复核员可直接对照 `GET /api/runs/{id}` 中 `report.diagnostics.reference_clarity_by_zone` 的原拟合值重算。

**保密点数线与披露判定。** 每次领表可传 `secrecy_min_zone_size`（不传则继承该运行参数 `minimum_zone_size`）；`zone_counts[z] < 线` 的座区为测点不足的敏感座区。同一运行（同一拟合）下**所有已发表的表**（跨各家承包商）的每个组均值都构成一条线性方程（组指示行），并加入 `Σ gap=0` 的中心化恒等式。系数矩阵在有理数域上精确求秩：若单位向量 `e_z` 落在行空间，则敏感座区 `z` 的差值被唯一确定。判定只依赖系数结构，不受舍入阈值影响。

**合并与停发。** 若申请的最细分组与会话历史合并后会唯一确定某个敏感差值，系统枚举申请组的全部粗化（集合划分），在所有安全粗化中选择**组数最多**的一个（同组数按规范 RGS 字典序确定唯一结果），合并组的区域取并集、均值按区等权重算，并在响应 `merge`/`privacy` 中返回 `partition`、合并前后组数、敏感座区、可识别座区、参与计算的历史表号和候选数。若连全部申请组合并成一组仍不安全（典型为历史旧表本身已隔离敏感座区，或历史方程已接近满秩），返回 `409 table_release_withheld` 及完整判定明细，**不分配表号、不写表**，并记录 `table.withheld` 审计。

**发号、幂等与并发。** 每张表有全局单调 `table_no`（`bigint identity`）和 `table_code`（`T-000001` 形式的存储生成列），表体含 `table_sha256`（对除哈希外的规范 JSON 求 SHA-256）。发号事务内对运行加 `pg_advisory_xact_lock(hashtextextended(run_id,0))`，并发领表串行化，后到请求一定能读到先提交的表并纳入方程；6 路并发验证得到连续表号且每张表的 `history_table_nos` 包含所有更小表号。`POST /api/tables` 支持 `Idempotency-Key`（按承包商+键唯一）：重试返回原表、原号、原哈希，HTTP 200 并带 `X-Idempotent-Replay: true`，不重复发号。`GET /api/tables/{table_no 或 T-xxxxxx}` 凭号回读**入库时的原表快照**；`GET /api/tables?run_id=...` 分页列出。

**角色边界。** `contractor` 登录后只能访问 `/api/tables`（以及 `/api/auth/me`、公开的 `/api/workflow`、`/healthz`）；对观测批次、运行详情/报告、`/release*` 与审计的访问返回 403。analyst/reviewer/reader 维持原有原拟合与发布产物权限，复核员照查原拟合。演示种子会自动创建 `contractor` / `Local-theater-2026!` 账号（角色约束由 `migrations/003_contractor_tables.sql` 扩展）。

```bash
# 纯规则单测（无需数据库）
cd backend && /opt/solo2611/python/bin/python -m pytest tests -q
# 端到端 66 项检查：先 docker compose up -d --build --wait，再
E2E_PG_DSN='postgresql://lab:local-lab-only@127.0.0.1:17776/lab' \
  python scripts/verify_table_flow.py
```

验证记录见 `deliverables/e2e_results.json`（13 张已发表、2 次停发，66/66 通过；本地无 Docker 时用解包的 PostgreSQL/Redis 跑同一脚本，DSN 指向 `127.0.0.1:17776` 信任库即可）。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `seat_zone` | 类别字符串 |
| `decay_s` | 0.1–8 |
| `clarity_db` | -30–40 |

调优字段为 `minimum_zone_size`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`seat_table.py` 是领表差值口径、精确线性披露判定与分组合并优化的纯领域核心。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；`routes/tables.py`、`services/tables.py`、`models/tables.py`、`schemas/tables.py` 实现领表发号、幂等、并发锁与回读。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束（`003_contractor_tables.sql` 增加 contractor 角色与 `seat_tables` 发号表）。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。
- `backend/tests/` 为领域规则与接线测试；`backend/scripts/verify_table_flow.py` 为端到端场景核验脚本。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
