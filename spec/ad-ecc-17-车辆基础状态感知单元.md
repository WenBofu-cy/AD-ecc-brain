# ECC-17-车辆基础状态感知单元 接口规格

---

## 基本信息

| 项 | 内容 |
|----|------|
| 模块编号 | ECC-17 |
| 模块名称 | 车辆基础状态感知单元 |
| 所属分区 | 六、车辆状态管理 |
| 核心职责 | 持续接收车辆自身非驾驶环境的基础状态信息，包括动力电池/燃油、胎压、故障码、车外温度、灯光状态等。将这些信息打包为统一的车辆基础状态快照，供 ECC 大脑各模块查询使用。本模块是 ECC 与车辆底层 CAN 总线 / BMS / OBD 系统的数据桥梁 |
| 依赖模块 | 车辆 BMS（电池管理系统）、TPMS（胎压监测系统）、OBD（故障诊断接口）、车身控制器（灯光/温度传感器） |
| 被依赖模块 | ECC-02（目标管理，提供续航约束）、ECC-18（续航里程估算单元，提供原始能源数据）、ECC-19（故障分级判定单元，提供故障码）、ECC-04（心智模拟，提供能源约束校验）、ECC-08（元认知，参考车辆状态进行安全降级） |


## 内部状态定义

| 状态 | 标识 | 含义 | 触发条件 |
|------|------|------|----------|
| 正常运行 | `NORMAL` | 所有传感器数据正常读取 | 系统初始化完成，CAN 通信正常 |
| 部分降级 | `DEGRADED` | 个别传感器数据源不可用，使用最后有效值 | 任一数据源通信超时 |
| 严重降级 | `SEVERE_DEGRADED` | 多个关键数据源不可用 | 两个及以上关键数据源通信中断 |
| 暂停服务 | `PAUSED` | 系统紧急熔断 | 收到紧急熔断指令 |


## 输入数据

| 输入项 | 数据类型 | 来源模块 | 触发条件 | 优先级 |
|--------|----------|----------|----------|:---:|
| 电池 SOC | Float（0–100%） | BMS（电池管理系统） | 周期性，1Hz | **高** |
| 电池健康度 SOH | Float（0–100%） | BMS | 周期性，0.1Hz | 普通 |
| 电池温度 | Float（℃） | BMS | 周期性，1Hz | **高** |
| 剩余燃油量 | Float（L 或 %） | 燃油表传感器（燃油车型） | 周期性，1Hz | **高** |
| 瞬时能耗 | Float（kWh/100km 或 L/100km） | BMS / 发动机 ECU | 周期性，1Hz | **高** |
| 胎压（四轮） | Float[4]（kPa 或 bar） | TPMS（胎压监测系统） | 周期性，0.2Hz | 普通 |
| 故障码列表 | List[String] | OBD 诊断接口 | 事件触发 | **高** |
| 车外温度 | Float（℃） | 车身控制器 / 外部温度传感器 | 周期性，1Hz | 普通 |
| 灯光状态 | Struct（近光/远光/转向/双闪/刹车灯） | 车身控制器 | 事件触发 | 普通 |
| 当前档位 | Enum（P/R/N/D） | 变速箱 ECU | 事件触发 | **高** |
| 当前车速 | Float（km/h） | ABS/ESP 模块 | 周期性，100Hz | **高** |
| CAN 通信状态 | Dict（节点ID : 响应状态） | CAN 网关 | 周期性，1Hz | **高** |
| 全局调度指令 | Enum（暂停/恢复/熔断） | ECC-12 资源调度模块 | 模式切换或紧急事件时 | **紧急** |


## 输出数据

| 输出项 | 数据类型 | 目标模块 | 输出条件 | 优先级 |
|--------|----------|----------|----------|:---:|
| 车辆基础状态快照 | Struct（见详表） | ECC 各模块（按需查询）、ECC-07（工作记忆缓存） | 每 100ms 周期性更新 | **高** |
| 能源状态更新通知 | Struct（SOC/燃油量 + 续航估算请求标记） | ECC-18 续航里程估算单元 | SOC 或燃油量变化 > 1% 时 | **高** |
| 故障码更新通知 | List[String]（新增故障码） | ECC-19 故障分级判定单元 | 新故障码出现时 | **高** |
| 胎压异常告警 | Struct（异常轮胎位置 + 当前胎压 + 偏差） | ECC-12 资源调度模块 | 胎压偏差 > 30% 时 | **高** |
| CAN 通信异常告警 | Struct（故障节点 + 持续时长） | ECC-12 资源调度模块 | CAN 节点超时 > 500ms | **高** |
| 感知状态上报 | Struct（当前状态 + 各数据源可用性 + 数据质量标记） | ECC-12 资源调度模块 | 每 1 秒周期性上报 | 普通 |

**车辆基础状态快照详表：**

```
VehicleStatusSnapshot {
    能源: {
        soc_pct: Float(0-100),           // 电池SOC（电动车）/ 燃油量（燃油车）
        soh_pct: Float(0-100),           // 电池健康度（电动车）
        fuel_level_pct: Float(0-100),    // 燃油量百分比（燃油车）
        remaining_range_km: Float,       // 预估剩余续航（由ECC-18计算后回填）
        energy_consumption_rate: Float,  // 当前瞬时能耗
        battery_temp_c: Float,           // 电池温度
    },
    底盘: {
        tire_pressure: Float[4],         // 四轮胎压（kPa）
        tire_pressure_ok: Bool,          // 胎压是否全部正常
        current_gear: Enum,              // 当前档位
        current_speed_kmh: Float,        // 当前车速
    },
    故障: {
        active_fault_codes: List[String], // 活跃故障码
        fault_level: Enum,               // 最高故障等级（由ECC-19判定后回填）
    },
    环境: {
        outside_temp_c: Float,           // 车外温度
        lighting_status: {               // 灯光状态
            low_beam: Bool,
            high_beam: Bool,
            turn_signal: Enum,
            hazard: Bool,
            brake_light: Bool,
        },
    },
    通信: {
        can_status: Dict,                // CAN节点通信状态
        data_quality: Enum,              // 数据质量标记：完整/部分缺失/严重缺失
    },
    时间戳: Float64
}
```


## 核心处理逻辑

```
FUNCTION vehicle_status_perception_main_loop():
    初始化数据缓存（各传感器最新有效值）
    初始化传感器超时计时器
    快照更新间隔 = 100ms
    last_snapshot_time = 0

    WHILE 系统运行中:
        // 1. 最高优先级：紧急熔断
        IF 收到紧急熔断指令:
            SET internal_state = PAUSED
            保留最后有效快照（其他模块仍可读取）
            CONTINUE

        // 2. 接收各传感器/ECU数据
        IF 收到 BMS 数据:
            更新缓存：soc, soh, battery_temp, energy_consumption_rate
            重置 BMS 超时计时器
        IF 收到燃油表数据:
            更新缓存：fuel_level
            重置燃油表超时计时器
        IF 收到 TPMS 数据:
            更新缓存：tire_pressure[4]
            重置 TPMS 超时计时器
            IF 任一胎压偏差 > 30%:
                向 ECC-12 发送胎压异常告警
        IF 收到 OBD 故障码:
            更新缓存：active_fault_codes
            IF 有新故障码:
                向 ECC-19 发送故障码更新通知
        IF 收到车身控制器数据:
            更新缓存：outside_temp, lighting_status, current_gear
            重置车身控制器超时计时器
        IF 收到车速数据:
            更新缓存：current_speed
            重置车速传感器超时计时器

        // 3. 周期性打包快照
        IF NOW() - last_snapshot_time >= 快照更新间隔:
            last_snapshot_time = NOW()

            // 3a. 传感器超时检查与降级
            FOR EACH 传感器 IN [BMS, TPMS, OBD, 车身控制器, 车速传感器]:
                IF 传感器.超时计时器 > 500ms:
                    标记该传感器数据为“超时”
                    使用最后有效值
                    向 ECC-12 发送 CAN 通信异常告警

            IF 两个及以上关键传感器超时:
                SET internal_state = SEVERE_DEGRADED
            ELSE IF 任一传感器超时:
                SET internal_state = DEGRADED
            ELSE:
                SET internal_state = NORMAL

            // 3b. 数据质量评估
            IF 所有传感器在线: 数据质量 = "完整"
            ELSE IF 仅非关键传感器离线: 数据质量 = "部分缺失"
            ELSE: 数据质量 = "严重缺失"

            // 3c. 打包快照
            快照 = VehicleStatusSnapshot{
                能源: {soc_pct, soh_pct, fuel_level_pct, remaining_range_km, energy_consumption_rate, battery_temp_c},
                底盘: {tire_pressure, tire_pressure_ok, current_gear, current_speed},
                故障: {active_fault_codes, fault_level},
                环境: {outside_temp_c, lighting_status},
                通信: {can_status, 数据质量},
                时间戳: NOW()
            }

            // 3d. 输出快照
            向 ECC-07 缓存车辆基础状态快照
            向 ECC-18 发送能源状态更新通知（若 soc/fuel_level 变化 > 1%）

        // 4. 周期性状态上报
        IF 距上次上报 >= 1秒:
            向 ECC-12 上报感知状态

        SLEEP 10ms
```


## 约束与异常处理

| 场景 | 处理方式 | 恢复条件 |
|------|----------|----------|
| BMS 通信超时（> 500ms） | 使用最后有效 SOC 值，标记 BMS 数据为“超时”，上报告警 | BMS 恢复通信 |
| TPMS 传感器故障（单轮） | 标记该轮胎压为“无效”，使用其他三轮均值估算 | 传感器恢复 |
| OBD 接口无响应 | 保留最后故障码列表，标记故障码数据为“可能过时” | OBD 恢复响应 |
| 车速信号丢失 | 使用 GPS 推算车速替代，标记数据质量降级 | 车速传感器恢复 |
| 多个关键传感器同时故障 | 状态=SEVERE_DEGRADED，触发 ECC-08 安全降级评估 | 传感器恢复 |
| 紧急熔断指令 | 保留最后有效快照，暂停更新 | 紧急解除后恢复 |


## 总线契约

| 总线 | 操作 | 数据内容 | 权限 | 说明 |
|------|------|----------|------|------|
| CAN 总线 | 读 | BMS 数据（SOC/SOH/温度/能耗） | 只读 | 周期性接收 |
| CAN 总线 | 读 | TPMS 胎压数据 | 只读 | 周期性接收 |
| CAN 总线 | 读 | OBD 故障码 | 只读 | 事件触发 |
| CAN 总线 | 读 | 车身控制器数据（温度/灯光/档位） | 只读 | 周期性/事件触发 |
| CAN 总线 | 读 | 车速数据 | 只读 | 100Hz 周期性 |
| MemoryBus | 读 | 全局调度指令 | 只读 | ECC-12 发送 |
| MemoryBus | 写 | 车辆基础状态快照 | 专属写入 | 向 ECC-07 缓存 |
| MemoryBus | 写 | 能源状态更新通知 | 事件触发写入 | 向 ECC-18 发送 |
| MemoryBus | 写 | 故障码更新通知 | 事件触发写入 | 向 ECC-19 发送 |
| MemoryBus | 写 | 胎压异常告警 | 事件触发写入 | 向 ECC-12 发送 |
| MemoryBus | 写 | CAN 通信异常告警 | 事件触发写入 | 向 ECC-12 发送 |
| MemoryBus | 写 | 感知状态上报 | 周期性写入 | 向 ECC-12 发送 |


## 安全边界

| 规则编号 | 内容 |
|:---:|------|
| S-01 | 本模块仅被动读取 CAN 总线数据，禁止向 CAN 总线写入任何数据，防止干扰车辆底层控制系统 |
| S-02 | 传感器数据超时时必须使用最后有效值并标记数据质量降级，不可凭空猜测或伪造数据 |
| S-03 | OBD 故障码更新时须立即通知 ECC-19 进行故障分级判定，不得延迟 |
| S-04 | 胎压偏差 > 30% 时须立即告警，偏差 > 50% 时须通知 ECC-08 触发安全降级评估 |
| S-05 | 紧急熔断时保留最后有效快照供其他模块继续查询，不得清空数据 |


## 接口校验用例

| 用例编号 | 前置条件 | 输入 | 预期输出 |
|----------|----------|------|----------|
| TC-17-01 | NORMAL，全传感器在线 | 完整 BMS+TPMS+OBD+车身控制器数据 | 打包完整车辆状态快照，数据质量=完整 |
| TC-17-02 | NORMAL，SOC 变化 > 1% | BMS SOC 从 75% 降至 73% | 向 ECC-18 发送能源状态更新通知 |
| TC-17-03 | NORMAL，新故障码出现 | OBD 上报新故障码 P0010 | 向 ECC-19 发送故障码更新通知 |
| TC-17-04 | NORMAL，胎压偏差 > 30% | 左前轮胎压 1.5bar（标准 2.3bar） | 向 ECC-12 发送胎压异常告警 |
| TC-17-05 | NORMAL，BMS 通信超时 600ms | BMS 无响应 | 使用最后有效 SOC，标记 BMS 超时，上报告警 |
| TC-17-06 | SEVERE_DEGRADED，BMS+OBD 同时故障 | 两个关键传感器超时 | 状态=SEVERE_DEGRADED，触发安全降级评估 |
| TC-17-07 | PAUSED，紧急熔断 | 紧急熔断指令 | 保留最后有效快照，暂停更新 |


## 质量自检清单

| 检查项 | 状态 |
|--------|:---:|
| 模块编号与分区归属正确 | ✅ |
| 依赖与被依赖模块编号完整 | ✅ |
| 内部状态机4个状态含触发条件 | ✅ |
| 输入/输出含数据类型、来源/目标模块、优先级 | ✅ |
| 车辆基础状态快照结构完整（能源/底盘/故障/环境/通信五维度） | ✅ |
| 核心处理逻辑伪代码含传感器数据接收、超时降级、数据质量评估、快照打包 | ✅ |
| 约束与异常覆盖BMS超时、TPMS故障、OBD无响应、车速丢失、多传感器故障、紧急熔断 | ✅ |
| 总线契约读写权限明确（CAN总线 + MemoryBus） | ✅ |
| 安全边界逐条列出（CAN只读、超时保守、故障码即时通知、胎压告警阈值、熔断保留数据） | ✅ |
| 校验用例覆盖正常打包、能源通知、故障码通知、胎压告警、传感器超时、严重降级、紧急熔断共7条 | ✅ |