# ECC-14-标准化意图格式封装单元 接口规格

---

## 基本信息

| 项 | 内容 |
|----|------|
| 模块编号 | ECC-14 |
| 模块名称 | 标准化意图格式封装单元 |
| 所属分区 | 五、决策输出与驾驶风格 |
| 核心职责 | 将决策输出单元生成的目标级行驶意图，按照 CerebellumBus 消息标准格式封装为 MCC 运动小脑可识别、可执行的结构化指令。负责填充消息信封、序列号、校验和、优先级标记等通用字段，确保下发指令的完整性和可追溯性。本模块是 ECC 大脑向 MCC 小脑下发指令前的最后一道格式化关口 |
| 依赖模块 | ECC-13（决策输出单元，提供目标级行驶意图）、ECC-15（驾驶风格适配单元，提供风格参数修正） |
| 被依赖模块 | ECC-16（意图下发接口单元，接收封装好的标准化指令） |


## 内部状态定义

| 状态 | 标识 | 含义 | 触发条件 |
|------|------|------|----------|
| 正常运行 | `NORMAL` | 正常接收意图并封装为标准化指令 | 系统初始化完成 |
| 格式封装中 | `ENCODING` | 正在将行驶意图转化为 CerebellumBus 标准消息格式 | 收到目标级行驶意图 |
| 校验确认中 | `VALIDATING` | 正在校验封装后的指令字段合法性 | 封装完成 |
| 暂停服务 | `PAUSED` | 系统紧急熔断 | 收到紧急熔断指令 |


## 输入数据

| 输入项 | 数据类型 | 来源模块 | 触发条件 | 优先级 |
|--------|----------|----------|----------|:---:|
| 目标级行驶意图 | Struct（意图类型 + 目标车道 + 目标速度 + 约束参数 + 原因标签 + 方案ID + 时间戳） | ECC-13 决策输出单元 | 决策输出完成后 | **高** |
| 驾驶风格适配参数 | Struct（风格类型 + 跟车时距调整 + 加减速特性调整 + 舒适/效率倾向） | ECC-15 驾驶风格适配单元 | 风格参数变更或每次意图下发时 | **高** |
| 当前车辆基础状态 | Struct（车速 + 档位 + 续航 + 故障等级 + 能源状态） | ECC-17 车辆基础状态感知单元 | 每100ms更新 | **高** |
| 全局调度指令 | Enum（暂停/恢复/熔断） | ECC-12 资源调度模块 | 模式切换或紧急事件时 | **紧急** |


## 输出数据

| 输出项 | 数据类型 | 目标模块 | 输出条件 | 优先级 |
|--------|----------|----------|----------|:---:|
| 标准化行驶意图指令 | Struct（完整 CerebellumBus 消息：信封 + 载荷 + 校验和） | ECC-16 意图下发接口单元 | 格式封装与校验完成后 | **高** |
| 封装状态上报 | Struct（当前状态 + 封装耗时 + 消息序列号 + 消息大小） | ECC-12 资源调度模块 | 每次封装完成后 | 普通 |


## 核心处理逻辑

```
FUNCTION intent_format_encoder_main_loop():
    初始化消息序列号计数器 = 0

    WHILE 系统运行中:
        // 1. 最高优先级：紧急熔断
        IF 收到紧急熔断指令:
            SET internal_state = PAUSED
            // 紧急情况下仍须生成紧急停车指令
            紧急意图 = 构造紧急停车意图()
            标准化指令 = 封装紧急指令(紧急意图, 序列号计数器++)
            向 ECC-16 发送标准化指令
            CONTINUE

        // 2. 接收目标级行驶意图
        IF 收到 ECC-13 目标级行驶意图:
            SET internal_state = ENCODING
            序列号计数器++

            // 2a. 应用驾驶风格适配
            风格参数 = 获取当前驾驶风格适配参数()
            调整后意图 = 应用风格适配(行驶意图, 风格参数)

            // 2b. 构造 CerebellumBus 消息载荷
            CASE 调整后意图.意图类型 OF:
                "CRUISE":
                    载荷 = {
                        intent_type: "CRUISE",
                        target_lane: 调整后意图.目标车道,
                        target_speed_kmh: 调整后意图.目标速度,
                        max_accel_ms2: 调整后意图.约束参数.最大加速度 ?? 2.0,
                        max_brake_ms2: 调整后意图.约束参数.最大减速度 ?? 3.0,
                        max_lateral_jerk_ms3: 调整后意图.约束参数.最大横向冲击度 ?? 3.0,
                        constraints: {
                            follow_time_gap_s: 调整后意图.约束参数.跟车时距 ?? 2.0,
                            min_ttc_s: 调整后意图.约束参数.最小TTC ?? 3.0,
                            speed_limit_kmh: 调整后意图.约束参数.当前路段限速,
                            no_lane_change: 调整后意图.约束参数.禁止变道标记 ?? False
                        },
                        light_commands: 构造灯光指令(调整后意图),
                        sequence_num: 序列号计数器
                    }

                "LANE_CHANGE":
                    载荷 = { ... 类似构造，包含 intent_type="LANE_CHANGE",
                            target_lane, target_speed_kmh, target_steering_angle_deg,
                            max_lateral_jerk_ms3, constraints, light_commands ... }

                "BRAKE":
                    载荷 = { ... intent_type="BRAKE",
                            target_brake_pressure_mpa: 调整后意图.约束参数.目标制动压力,
                            target_decel_ms2: 调整后意图.约束参数.目标减速度,
                            brake_mode: 调整后意图.约束参数.制动模式,
                            is_emergency: 调整后意图.约束参数.紧急制动标记,
                            max_pressure_build_time_ms: 调整后意图.约束参数.最大建压时间,
                            light_commands ... }

                "TURN":
                    载荷 = { ... intent_type="TURN",
                            target_steering_angle_deg, target_speed_kmh,
                            max_lateral_jerk_ms3, constraints, light_commands ... }

                "PARK":
                    载荷 = { ... intent_type="PARK",
                            target_speed_kmh: 0,
                            constraints: { engage_epb: True, hazard_lights: True } ... }

                "CHARGING":
                    载荷 = { ... intent_type="CHARGING",
                            target_speed_kmh, constraints: { charging_station_coord ... } ... }

            // 2c. 构造 CerebellumBus 消息信封
            信封 = {
                msg_id: 生成唯一消息ID(),
                source_module: "ECC-14",
                target_module: "MCC-01",
                msg_type: "DRIVING_INTENT",
                priority: IF 调整后意图.意图类型 == "BRAKE" AND 调整后意图.约束参数.紧急制动 THEN "CRITICAL" ELSE "HIGH",
                timestamp: NOW(),
                sequence_num: 序列号计数器,
                payload: 载荷,
                checksum: 计算MD5(载荷)
            }

            // 2d. 字段完整性校验
            SET internal_state = VALIDATING
            校验结果 = 校验消息完整性(信封)
            IF 校验结果.不通过:
                向 ECC-12 上报告警（“标准化封装校验失败”）
                使用上一帧有效指令作为兜底
                SET internal_state = NORMAL
                CONTINUE

            // 2e. 输出标准化指令
            向 ECC-16 发送标准化行驶意图指令(信封)
            向 ECC-12 上报封装状态
            SET internal_state = NORMAL

        SLEEP 2ms
```


## 约束与异常处理

| 场景 | 处理方式 | 恢复条件 |
|------|----------|----------|
| 意图封装时关键字段缺失 | 使用默认安全值填充，上报告警 | 下一帧意图字段恢复完整 |
| 驾驶风格参数未加载 | 使用“标准通勤”默认风格参数，上报告警 | 风格参数加载完成 |
| 封装校验不通过（消息格式错误） | 使用上一帧有效指令作为兜底，上报告警 | 下一帧校验通过 |
| 序列号计数器溢出 | 重置为0（UInt32 范围，极少发生），记录日志 | — |
| 紧急熔断指令 | 强制生成紧急停车指令（最高优先级），跳过风格适配 | 紧急解除后恢复正常封装 |


## 总线契约

| 总线 | 操作 | 数据内容 | 权限 | 说明 |
|------|------|----------|------|------|
| MemoryBus | 读 | 目标级行驶意图 | 只读 | ECC-13 发送 |
| MemoryBus | 读 | 驾驶风格适配参数 | 只读 | ECC-15 发送 |
| MemoryBus | 读 | 当前车辆基础状态 | 只读 | ECC-17 发送 |
| MemoryBus | 读 | 全局调度指令 | 只读 | ECC-12 发送 |
| CerebellumBus | 写 | 标准化行驶意图指令 | 专属写入 | 向 ECC-16 发送 |
| MemoryBus | 写 | 封装状态上报 | 周期性写入 | 向 ECC-12 发送 |


## 安全边界

| 规则编号 | 内容 |
|:---:|------|
| S-01 | 所有下发给 MCC 的指令必须经过本模块格式封装，不可绕过。ECC-16 仅接收本模块输出的标准化指令 |
| S-02 | 紧急熔断时生成的紧急停车指令优先级强制设为 CRITICAL，跳过驾驶风格适配，以最快速度下发 |
| S-03 | 封装校验不通过时，必须使用上一帧有效指令作为兜底，不得下发不完整的指令 |
| S-04 | 消息序列号单调递增，用于 MCC 侧检测丢帧和乱序 |


## 接口校验用例

| 用例编号 | 前置条件 | 输入 | 预期输出 |
|----------|----------|------|----------|
| TC-14-01 | NORMAL，巡航意图 | 行驶意图（CRUISE，目标100km/h，2车道，限速120） | 封装为 CerebellumBus DRIVING_INTENT 消息，字段完整 |
| TC-14-02 | NORMAL，紧急制动意图 | 行驶意图（BRAKE，紧急，减速度8m/s²） | 消息优先级=CRITICAL，含刹车灯闪烁标记 |
| TC-14-03 | NORMAL，关键字段缺失（缺目标速度） | 行驶意图（CRUISE，目标速度=null） | 使用默认安全值50km/h，上报告警 |
| TC-14-04 | NORMAL，驾驶风格参数未加载 | 行驶意图正常，风格参数=null | 使用“标准通勤”默认参数，上报告警 |
| TC-14-05 | NORMAL，封装校验不通过 | 封装后消息格式异常 | 使用上一帧有效指令兜底，上报告警 |
| TC-14-06 | PAUSED，紧急熔断 | 紧急熔断指令 | 强制生成紧急停车指令（CRITICAL优先级），跳过风格适配 |


## 质量自检清单

| 检查项 | 状态 |
|--------|:---:|
| 模块编号与分区归属正确 | ✅ |
| 依赖与被依赖模块编号完整 | ✅ |
| 内部状态机4个状态含触发条件 | ✅ |
| 输入/输出含数据类型、来源/目标模块、优先级 | ✅ |
| 核心处理逻辑伪代码含6种意图类型的 CerebellumBus 载荷构造 | ✅ |
| 约束与异常覆盖字段缺失、风格未加载、校验失败、序列号溢出、紧急熔断 | ✅ |
| 总线契约明确（首次引入 CerebellumBus 写入） | ✅ |
| 安全边界逐条列出（不可绕过、紧急优先级、兜底机制、序列号单调） | ✅ |
| 校验用例覆盖正常封装、紧急制动、字段缺失、风格未加载、校验失败、紧急熔断共6条 | ✅ |