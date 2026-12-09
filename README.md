# FabScope · 半导体前道工序可视化与良率分析平台

面向 12 英寸晶圆厂前道产线的可视化看板：把**工艺路线、在制品分布、晶圆级良率、设备状态**放在同一个视图体系里，
用于快速定位瓶颈工步和异常批次。

> 数据为确定性生成的仿真数据（300mm 晶圆 / 8mm die / 25 片一批），不涉及任何真实产线信息。

**在线体验**：<https://wbapp-up6mq0lgdvtc7tyawsr8qg.apps.workbuddy.host/?sharecode=T5F2YECCNU>

![演示](./docs/demo.gif)

![总览](./shots/overview.png)

## 为什么做这个

半导体前道的管理系统（MES / YMS）通常是几套彼此割裂的商业软件：工艺工程师看流程，设备工程师看机台，
良率工程师看 Wafer Map，而排产的人只看 Excel。这个项目把它们收敛到一套界面里，重点解决三个问题：

1. **瓶颈定位**：哪个工步的缓存区快满了，会卡住上游投料
2. **良率归因**：这一批晶圆的不良是随机的，还是有空间规律（中心 / 边缘 / 划伤 / 团聚）
3. **设备可用性**：机台的换型、保养、停机占了多少时间

## 功能

| 视图 | 内容 |
|---|---|
| 总览 | 6 项 KPI、良率趋势与 3σ 控制图、设备状态环图、瓶颈工步 Top5、异常提醒 |
| 工序流程 | 两条工艺路线的蛇形流程图（X6），节点按缓存区占用率着色，点击查看工步详情，含返工回流边 |
| 在制品 | 批次级在制明细，支持按工步 / 状态 / 批次号筛选，热批优先排序，随路线联动 |
| 晶圆良率 | 1057 颗 die 的 Wafer Map，逐颗 hover 查看坐标与良品状态，7 种缺陷形态，随路线联动 |
| 设备状态 | 17 台机台的 24 小时状态时间轴（加工 / 换型 / 空闲 / 保养 / 停机）与利用率 |

<p align="center">
  <img src="./shots/flow-RT-28LP.png" width="49%" />
  <img src="./shots/flow-RT-40HV.png" width="49%" />
</p>
<p align="center">
  <img src="./shots/wip-RT-40HV.png" width="49%" />
  <img src="./shots/wafer-RT-28LP.png" width="49%" />
</p>

![设备状态](./shots/equipment.png)


## 两条工艺路线

两个产品走的是**不同的工艺分支**，不是同一套流程换个名字：

| | RT-28LP · 28nm 低功耗逻辑 | RT-40HV · 40nm 高压显示驱动 |
|---|---|---|
| 工步数 | 16 | 15 |
| 关键工序 | 轻掺杂 LDD → 侧墙沉积 → 侧墙刻蚀 → 源漏注入 | 高压阱注入 → 厚栅氧沉积 → 双栅氧光刻 → 厚栅氧回刻 → 阈值调整注入 |
| 量测卡点 | 膜厚量测（第 11 道） | 栅氧厚度量测（第 9 道，inline 卡点） |
| 终点 | 通孔刻蚀 → 缺陷检测 | 介质平坦化 → 缺陷检测 |

逻辑平台靠 LDD + 侧墙做短沟道控制，高压驱动要单独生长厚栅氧再回刻出双栅氧结构，
两者在设备组占用、缓存区容量、单批周期上都不一样，所以瓶颈工序也不同。

## 架构

![架构图](./docs/architecture.svg)

前后端同源部署：`vite build` 直接输出到 `backend/app/static`，由 FastAPI 的 `StaticFiles` 托管，
生产环境只需一个进程一个端口。

## 快速开始

```bash
# 1. 后端
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8021

# 2. 前端（开发态，自动代理 /api 到 8021）
cd web
npm install
npm run dev          # http://localhost:5173

# 3. 生产构建（产物写入 backend/app/static，刷新 8021 即可）
npm run build
```

首次启动会自动建表并灌入种子数据（90 批次 / 2250 片晶圆 / 180 天良率，约 4 秒）。
如果库里最新一天早于昨天，启动时会整体重建，避免演示数据过期。

## 部署

镜像构建（前端在 Node 阶段构建，产物由 FastAPI 托管，最终单进程单端口）：

```bash
docker compose up -d --build     # http://localhost:8021
```

云端托管只需一条约定：服务监听 `PORT` 环境变量并绑定 `0.0.0.0`，
`backend/start.py` 已经做了这层收口，平台注入端口即可启动。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/overview` | KPI、瓶颈 Top5、告警、设备状态分布 |
| GET | `/api/process-flow?route=RT-28LP` | 工步节点坐标 + 连线（含返工边） |
| GET | `/api/wip?route=&step=&status=&q=&limit=` | 在制批次列表，返回全量计数 |
| GET | `/api/lots/{lot_no}/wafers` | 批次内 25 片晶圆的良率与缺陷形态 |
| GET | `/api/wafer/{id}` | 单片 die 级数据（1057 颗） |
| GET | `/api/equipment?hours=24` | 机台时间轴与利用率 |
| GET | `/api/yield/trend?route=&days=` | 良率序列 + 3σ 控制限 |

## 数据模型

```
routes ──< steps ──< lots ──< wafers
                    │
                    └─ equipment（按 eq_group 关联 steps）

yield_daily（按天 × 路线汇总，用于趋势与 SPC）
```

关键设计取舍：

**1. die 级数据不落库。**
1500 片 × 1057 die ≈ 159 万行，写入慢、占空间，而演示与回放只需要「同一片晶圆每次打开都一样」。
因此只存 `(seed, pattern)`，由 `wafer.py` 用 `Random(seed)` 确定性重建，并做 `lru_cache`。
一次重建约 1ms，接口 P95 在 30ms 以内。

**2. 设备时序按需生成。**
24 小时 × 17 台机台的明细在真实 MES 里是千万级时序数据，本项目用确定性伪数据按请求生成，
保证每次刷新看到的是同一份，同时不占用存储。

**3. 瓶颈工序按工步代码跨路线合并。**
两条工艺路线各有一份 `ETCH-02`，直接按 `step_id` 排序会出现重复项；
先按 `code` 聚合 `wip / cap` 再比较，才是「这个工步在全厂的压力」。

**4. 工艺路线按产品独立定义。**
两条路线共用同一套工步模板时，切换产品看到的流程图完全一样，这在业务上是错的。
现在每条路线独立定义工步序列，布局按实际工步数动态分页（4 列蛇形），
完成度、返工边、瓶颈聚合全部跟着路线走，不再有写死的 16。

**5. 良率按批次聚集。**
真实产线的缺陷形态通常是批次级异常（同一台设备、同一批工艺参数），
所以种子数据里 30% 的批次共享一种缺陷形态，批内 78% 的晶圆复现该形态。

## 测试

```bash
cd backend
pytest tests -q        # 13 passed
```

覆盖四类容易回归的点：die 图确定性重建、缺陷模式良率排序、聚合口径（瓶颈去重 / 在制计数 / 热批排序）、
设备时间轴无空洞无重叠。测试库指向临时文件，不会污染开发库。

## 技术栈

- **前端**：Vue 3.5、TypeScript、Vite 6、@antv/x6 2.19、ECharts 5（按需引入 + 手动分包）
- **后端**：FastAPI、SQLAlchemy 2.0、Uvicorn
- **数据**：SQLite（开发）/ PostgreSQL（生产，改 `DATABASE_URL` 即可）
- **部署**：多阶段 Dockerfile + docker compose，镜像内前端产物由 FastAPI 直接托管

## 已知限制

- 数据为仿真数据，未对接真实 MES / SECS-GEM 接口
- 设备时间轴是请求时生成的，不支持按历史时刻回放
- Wafer Map 逐颗 die 渲染（1057 个 `<rect>`），若扩展到 3000 die 以上需要改成分层 Canvas
- 无鉴权与多租户，定位是单厂单产线的分析看板

## 后续规划

- [ ] 接入 SECS/GEM 采集层（参考 `secsgem` 驱动）替换仿真数据
- [ ] Wafer Map 缺陷形态自动分类（WM-811K / MixedWM38 训练）
- [ ] 良率异常自动归因：把「工步 × 设备 × 时段」与良率下降做相关性排序
- [ ] 排产建议：基于瓶颈工序的在制压力给出投料节流建议

## License

MIT
