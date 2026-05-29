# AD-ecc-brain：自动驾驶 ECC 认知大脑

**EM-Core 认知中枢 · 自动驾驶专项实现**

> 版本：V1.0
> 原创提出者：文波福
> 开源协议：CC BY 4.0（知识共享署名 4.0 国际许可证）
> 所属体系：EM-Core AD 自动驾驶认知系统
> 配套仓库：[EM-Core-AD-Spec](https://gitee.com/expanding-research/em-core-ad-spec)（总规范）｜ [AD-mlnf-mem](https://gitee.com/expanding-research/ad-mlnf-mem)（记忆中枢）｜ [AD-mcc-cerebellum](https://gitee.com/expanding-research/ad-mcc-cerebellum)（运动小脑）


## 一、仓库定位

本仓库为 EM-Core 通用智能系统中 **ECC 认知大脑** 的自动驾驶专项实现仓库，是自动驾驶整车唯一决策中枢。

AD-ecc-brain 承接导航任务、车辆基础状态、多模态传感器数据，联动固定知识底座与双漏斗记忆系统，完成全局路径规划、场景理解、意图预判、能源管理、决策输出、安全降级与终局自救援的全部认知功能。只输出目标级行驶意图，不直接操控车辆硬件。


## 二、模块总览（47 模块）

### 核心认知模块（ECC-01 至 ECC-12）

| 编号 | 模块名称 |
|:---:|------|
| ECC-01 | [情境解析模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-01-情境解析模块.md) |
| ECC-02 | [目标管理模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-02-目标管理模块.md) |
| ECC-03 | [因果推理模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-03-因果推理模块.md) |
| ECC-04 | [心智模拟模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-04-心智模拟模块.md) |
| ECC-05 | [伦理仲裁模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-05-伦理仲裁模块.md) |
| ECC-06 | [类比迁移模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-06-类比迁移模块.md) |
| ECC-07 | [工作记忆模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-07-工作记忆模块.md) |
| ECC-08 | [元认知模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-08-元认知模块.md) |
| ECC-09 | [内生动机模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-09-内生动机模块.md) |
| ECC-10 | [社会心智模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-10-社会心智模块.md) |
| ECC-11 | [抽象创造模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-11-抽象创造模块.md) |
| ECC-12 | [资源全域调度模块](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-12-资源全域调度模块.md) |

### 决策输出（13–16）

| 编号 | 模块名称 |
|:---:|------|
| 13 | [决策输出单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-13-决策输出单元.md) |
| 14 | [标准化意图格式封装单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-14-标准化意图格式封装单元.md) |
| 15 | [驾驶风格适配单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-15-驾驶风格适配单元.md) |
| 16 | [意图下发接口单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-16-意图下发接口单元.md) |

### 车辆状态管理（17–19）

| 编号 | 模块名称 |
|:---:|------|
| 17 | [车辆基础状态感知单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-17-车辆基础状态感知单元.md) |
| 18 | [续航里程估算单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-18-续航里程估算单元.md) |
| 19 | [故障分级判定单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-19-故障分级判定单元.md) |

### 系统运维与日志追溯（20–23）

| 编号 | 模块名称 |
|:---:|------|
| 20 | [决策摘要生成单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-20-决策摘要生成单元.md) |
| 21 | [冷启动全车自检编排单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-21-冷启动全车自检编排单元.md) |
| 22 | [OTA升级管控单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-22-OTA升级管控单元.md) |
| 23 | [行车日志与责任判定数据留存单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-23-行车日志与责任判定数据留存单元.md) |

### 乡村非铺装道路专项（24–28）

| 编号 | 模块名称 |
|:---:|------|
| 24 | [非铺装道路场景识别单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-24-非铺装道路场景识别单元.md) |
| 25 | [路面可通过性判定单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-25-路面可通过性判定单元.md) |
| 26 | [窄路会车策略单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-26-窄路会车策略单元.md) |
| 27 | [坑洼障碍局部避让单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-27-坑洼障碍局部避让单元.md) |
| 28 | [无标线路段虚拟车道划分单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-28-无标线路段虚拟车道划分单元.md) |

### 驾驶场景分类（29）

| 编号 | 模块名称 |
|:---:|------|
| 29 | [驾驶场景分类单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-29-驾驶场景分类单元.md) |

### 路权与调度专项（30–34）

| 编号 | 模块名称 |
|:---:|------|
| 30 | [多目标路权排序单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-30-多目标路权排序单元.md) |
| 31 | [障碍物清障分级求助单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-31-障碍物清障分级求助单元.md) |
| 32 | [车载辅助设备管控单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-32-车载辅助设备管控单元.md) |
| 33 | [远程车主通信单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-33-远程车主通信单元.md) |
| 34 | [V2X协同通信接口单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-34-V2X协同通信接口单元.md) |

### 感知专项（35–36）

| 编号 | 模块名称 |
|:---:|------|
| 35 | [特种车辆检测与让行单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-35-特种车辆检测与让行单元.md) |
| 36 | [施工区与事故现场识别及应对单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-36-施工区事故现场识别与应对单元.md) |

### 决策专项（37–40）

| 编号 | 模块名称 |
|:---:|------|
| 37 | [环岛通行决策单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-37-环岛通行决策单元.md) |
| 38 | [匝道汇入汇出决策单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-38-匝道汇入汇出决策单元.md) |
| 39 | [无保护左转决策单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-39-无保护左转决策单元.md) |
| 40 | [高速公路编队行驶单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-40-高速公路编队行驶单元.md) |

### 安全专项（41–43）

| 编号 | 模块名称 |
|:---:|------|
| 41 | [紧急制动预触发单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-41-紧急制动预触发单元.md) |
| 42 | [碰撞后自动响应单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-42-碰撞后自动响应单元.md) |
| 43 | [数据记录与事故重建单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-43-数据记录与事故重建单元.md) |

### 系统运维与传感器健康（44–46）

| 编号 | 模块名称 |
|:---:|------|
| 44 | [传感器自清洁与维护单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-44-传感器自清洁与维护单元.md) |
| 45 | [冷启动全车自检编排单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-45-冷启动全车自检编排单元.md) |
| 46 | [OTA升级管控单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-46-OTA升级管控单元.md) |

### 人机交互与乘客体验（47）

| 编号 | 模块名称 |
|:---:|------|
| 47 | [乘客舒适度评估与调节单元](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-47-乘客舒适度评估与调节单元.md) |


## 三、目录结构

```
AD-ecc-brain/
├── README.md
├── LICENSE
├── spec/                  ← 47个模块接口规格文档
│   ├── README.md
│   ├── ad-ecc-01-情境解析模块.md
│   └── ...
├── src/                   ← 47个模块 Python 源代码
│   ├── [bus.py](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/src/bus.py)
│   ├── [main.py](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/src/main.py)
│   ├── [module_registry.py](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/src/module_registry.py)
│   └── ...
└── .gitignore
```


## 四、与 AD-mlnf-mem、AD-mcc-cerebellum 的协同

| 数据流方向 | 内容 |
|-----------|------|
| 本仓库 → [AD-mlnf-mem](https://gitee.com/expanding-research/ad-mlnf-mem) | 经验查询请求、经验写入请求 |
| [AD-mlnf-mem](https://gitee.com/expanding-research/ad-mlnf-mem) → 本仓库 | 匹配经验列表、查询回执 |
| 本仓库 → [AD-mcc-cerebellum](https://gitee.com/expanding-research/ad-mcc-cerebellum) | 标准化目标级行驶意图 |
| [AD-mcc-cerebellum](https://gitee.com/expanding-research/ad-mcc-cerebellum) → 本仓库 | 执行状态反馈、偏差告警 |

跨系统通信通过 [ECC-12](https://gitee.com/expanding-research/ad-ecc-brain/blob/master/spec/ad-ecc-12-资源全域调度模块.md) 资源全域调度模块统一中转。


## 五、开源协议

本仓库内容采用 **CC BY 4.0**（知识共享署名 4.0 国际许可证）进行全球开源授权。

- 必须显著保留原作者署名：**文波福**
- 架构首创权永久归属原作者，不可剥夺、不可转移


## 六、学术引用

文波福. AD-ecc-brain V1.0——自动驾驶 ECC 认知大脑模块定稿[EB/OL]. 2026.


## 七、联系方式

- **原创提出者**：文波福
- **邮箱**：710705008@qq.com
- **首发平台**：知乎、CSDN、稀土掘金、GitHub
- **Gitee 组织**：拓研（expanding-research）


## 八、镜像仓库

本仓库同步镜像至 [GitHub](https://github.com/expanding-research/ad-ecc-brain)