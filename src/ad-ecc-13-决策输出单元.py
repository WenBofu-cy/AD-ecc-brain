#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-13
模块名称: 决策输出单元
所属分区: 五、决策输出与驾驶风格
核心职责: 将心智模拟模块选出的最优行驶方案转化为结构化的目标级行驶意图。
          是 ECC 认知大脑决策链路的最后一步，负责将高层策略翻译为 MCC 运动小脑
          可执行的标准指令格式。本模块不涉及底层操控参数，仅输出目标级意图。

依赖模块:
    ECC-04(心智模拟，提供最优行驶方案),
    ECC-14(标准化意图格式封装单元，接收结构化意图)
被依赖模块:
    ECC-14(消费目标级行驶意图进行格式封装)

安全约束:
  S-01: 本模块不涉及底层操控参数，仅输出目标级意图
  S-02: 目标速度不得超过当前路段法定限速，编译期硬编码截断
  S-03: 意图校验不通过时，必须使用上一帧有效意图作为兜底，不得输出不完整的意图
  S-04: 紧急熔断时，必须生成紧急停车意图，不得延迟
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class IntentType(Enum):
    """行驶意图类型"""
    CRUISE = "巡航"
    LANE_CHANGE = "变道"
    BRAKE = "制动"
    TURN = "转弯"
    PARK = "停车"
    CHARGING = "补能导航"


class ConvertState(Enum):
    """决策输出单元内部状态"""
    NORMAL = "normal"
    CONVERTING = "converting"
    VALIDATING = "validating"
    PAUSED = "paused"


# ==================== 数据结构 ====================

@dataclass
class OptimalPlan:
    """最优行驶方案（来自 ECC-04）"""
    plan_id: str = ""
    action_sequence: Dict[str, Any] = field(default_factory=dict)
    expected_trajectory: List[Tuple[float, float]] = field(default_factory=list)
    energy_check_result: Dict[str, Any] = field(default_factory=dict)
    evaluation_matrix: Dict[str, float] = field(default_factory=dict)
    decision_reason: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class SceneContext:
    """当前场景上下文"""
    scene_type: str = "未知"
    risk_level: str = "低"
    constraint_list: Dict[str, Any] = field(default_factory=dict)
    target_distribution: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class VehicleState:
    """当前车辆基础状态"""
    speed_kmh: float = 0.0
    gear: str = "D"
    range_km: float = 0.0
    fault_level: int = 0


@dataclass
class RouteConstraint:
    """全局路径约束"""
    current_segment_type: str = "urban"
    speed_limit_kmh: float = 120.0
    recommended_lane: int = 1


@dataclass
class DrivingIntent:
    """目标级行驶意图"""
    intent_id: str = field(default_factory=lambda: f"INT-{uuid.uuid4().hex[:8]}")
    intent_type: IntentType = IntentType.CRUISE
    target_lane: int = 1
    target_speed_kmh: float = 0.0
    constraint_params: Dict[str, Any] = field(default_factory=dict)
    reason_label: str = ""
    timestamp: float = field(default_factory=time.time)
    source_plan_id: str = ""


# ==================== 主类定义 ====================

class DecisionOutputUnit:
    """
    决策输出单元
    
    职责:
    1. 接收 ECC-04 的最优行驶方案
    2. 将其转化为标准化目标级行驶意图
    3. 校验意图完整性与合法性
    4. 输出至 ECC-14 进行格式封装
    """

    def __init__(self):
        self.module_id = "ad-ecc-13"
        self.module_name = "决策输出单元"
        self.version = "V1.0"

        # 内部状态
        self.state = ConvertState.NORMAL
        self.last_valid_intent: Optional[DrivingIntent] = None

        # 统计
        self._total_conversions = 0
        self._total_validation_failures = 0
        self._total_emergency_stops = 0

        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_scene = None         # Callable[[], SceneContext]
        self._query_vehicle_state = None # Callable[[], VehicleState]
        self._query_route_constraint = None # Callable[[], RouteConstraint]
        self._publish_to_bus = None      # Callable[[str, Any], None]

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_scene_query(self, callback):
        self._query_scene = callback

    def set_vehicle_state_query(self, callback):
        self._query_vehicle_state = callback

    def set_route_constraint_query(self, callback):
        self._query_route_constraint = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主转化入口 ==========
    def convert_to_intent(self, optimal_plan: OptimalPlan) -> Optional[DrivingIntent]:
        """
        将最优方案转化为目标级行驶意图
        
        Args:
            optimal_plan: 来自 ECC-04 的最优方案
            
        Returns:
            行驶意图，若校验失败则返回上一帧有效意图
        """
        if self.state == ConvertState.PAUSED:
            return self._generate_emergency_intent()

        self.state = ConvertState.CONVERTING
        self._total_conversions += 1

        # 获取上下文
        scene = self._query_scene() if self._query_scene else SceneContext()
        vehicle_state = self._query_vehicle_state() if self._query_vehicle_state else VehicleState()
        route_constraint = self._query_route_constraint() if self._query_route_constraint else RouteConstraint()

        # 提取方案中的主动作
        action = optimal_plan.action_sequence.get("primary_action", "")
        target_speed = optimal_plan.action_sequence.get("target_speed", 0.0)
        target_lane = optimal_plan.action_sequence.get("target_lane", 1)

        # 根据动作类型生成意图
        intent_type, constraint_params = self._build_intent_by_action(
            action, optimal_plan, target_speed, target_lane, route_constraint, scene
        )

        # 目标速度不超过路段限速
        if target_speed > route_constraint.speed_limit_kmh:
            target_speed = route_constraint.speed_limit_kmh
            self._log_event("SPEED_CLIPPED", {
                "original": optimal_plan.action_sequence.get("target_speed", 0),
                "clipped": target_speed,
                "limit": route_constraint.speed_limit_kmh
            })

        # 附加通用约束
        constraint_params["路段限速"] = route_constraint.speed_limit_kmh
        constraint_params["禁止变道"] = scene.constraint_list.get("禁止变道", False)

        # 生成意图
        intent = DrivingIntent(
            intent_type=intent_type,
            target_lane=target_lane,
            target_speed_kmh=target_speed,
            constraint_params=constraint_params,
            reason_label=optimal_plan.decision_reason,
            source_plan_id=optimal_plan.plan_id
        )

        # 校验意图完整性
        self.state = ConvertState.VALIDATING
        if not self._validate_intent(intent):
            self._total_validation_failures += 1
            self._log_event("VALIDATION_FAILED", {"plan_id": optimal_plan.plan_id})
            # 使用上一帧有效意图兜底
            if self.last_valid_intent:
                self.state = ConvertState.NORMAL
                return self.last_valid_intent
            # 没有任何有效意图，生成保守兜底
            self.state = ConvertState.NORMAL
            return self._generate_conservative_intent()

        # 输出到总线
        if self._publish_to_bus:
            self._publish_to_bus("driving_intent", intent)

        self.last_valid_intent = intent
        self.state = ConvertState.NORMAL
        return intent

    # ========== 意图构建 ==========
    def _build_intent_by_action(self, action: str, plan: OptimalPlan,
                                target_speed: float, target_lane: int,
                                route_constraint: RouteConstraint,
                                scene: SceneContext) -> Tuple[IntentType, Dict[str, Any]]:
        """根据动作类型构建意图"""
        action_lower = action.lower()

        if "巡航" in action_lower or "cruise" in action_lower or "保持" in action_lower:
            intent_type = IntentType.CRUISE
            params = {
                "跟车时距_s": plan.action_sequence.get("follow_time_gap", 2.0),
                "最小TTC_s": plan.action_sequence.get("min_ttc", 3.0),
            }

        elif "变道" in action_lower or "lane_change" in action_lower:
            intent_type = IntentType.LANE_CHANGE
            params = {
                "变道方向": plan.action_sequence.get("lane_change_direction", "左"),
                "安全间隙_m": plan.action_sequence.get("safety_gap_m", 3.5),
                "最大横向冲击度": 3.0,
            }

        elif "制动" in action_lower or "brake" in action_lower or "减速" in action_lower:
            intent_type = IntentType.BRAKE
            is_emergency = plan.action_sequence.get("is_emergency", False)
            params = {
                "目标减速度": plan.action_sequence.get("target_deceleration", 3.0),
                "最大建压时间_ms": 80 if is_emergency else 200,
                "制动模式": "EMERGENCY" if is_emergency else "COMFORT",
            }
            if is_emergency:
                params["刹车灯闪烁"] = True

        elif "转弯" in action_lower or "turn" in action_lower:
            intent_type = IntentType.TURN
            params = {
                "转弯方向": plan.action_sequence.get("turn_direction", "左"),
                "轨迹曲率半径_m": plan.action_sequence.get("curvature_radius", 15.0),
                "最大横向冲击度": 2.0,
            }

        elif "停车" in action_lower or "park" in action_lower:
            intent_type = IntentType.PARK
            params = {
                "停车位置": plan.action_sequence.get("parking_position", "当前车道"),
                "靠边停车": plan.action_sequence.get("pull_over", False),
                "自动驻车": True,
            }

        elif "补能" in action_lower or "充电" in action_lower or "加油" in action_lower:
            intent_type = IntentType.CHARGING
            params = {
                "目标站点": plan.action_sequence.get("station_coordinates", (0.0, 0.0)),
                "续航紧张等级": plan.energy_check_result.get("level", "正常"),
            }

        else:
            # 无法识别的动作，使用保守巡航兜底
            intent_type = IntentType.CRUISE
            params = {
                "跟车时距_s": 3.0,
                "最小TTC_s": 4.0,
            }
            self._log_event("UNKNOWN_ACTION", {"action": action})

        return intent_type, params

    # ========== 校验 ==========
    def _validate_intent(self, intent: DrivingIntent) -> bool:
        """校验意图完整性与合法性"""
        if intent.intent_type is None:
            return False
        if intent.target_speed_kmh < 0:
            return False
        if intent.target_lane < 0:
            return False
        if intent.constraint_params is None:
            return False
        return True

    # ========== 兜底意图 ==========
    def _generate_emergency_intent(self) -> DrivingIntent:
        """生成紧急停车意图"""
        self._total_emergency_stops += 1
        self._log_event("EMERGENCY_INTENT_GENERATED", {})
        return DrivingIntent(
            intent_type=IntentType.BRAKE,
            target_lane=1,
            target_speed_kmh=0.0,
            constraint_params={
                "目标减速度": 8.0,
                "最大建压时间_ms": 80,
                "制动模式": "EMERGENCY",
                "刹车灯闪烁": True,
            },
            reason_label="紧急熔断",
        )

    def _generate_conservative_intent(self) -> DrivingIntent:
        """生成保守兜底意图"""
        return DrivingIntent(
            intent_type=IntentType.CRUISE,
            target_lane=1,
            target_speed_kmh=30.0,
            constraint_params={
                "跟车时距_s": 4.0,
                "最小TTC_s": 5.0,
            },
            reason_label="兜底策略",
        )

    # ========== 日志与统计 ==========
    def _log_event(self, event_type: str, details: Dict[str, Any]) -> None:
        self._pending_logs.append({
            "log_id": f"log-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "source_module": self.module_id,
            "details": details,
            "timestamp": time.time()
        })

    def collect_pending_logs(self) -> List[Dict[str, Any]]:
        logs = self._pending_logs.copy()
        self._pending_logs.clear()
        return logs

    def get_statistics(self) -> Dict[str, Any]:
        return {
            "total_conversions": self._total_conversions,
            "validation_failures": self._total_validation_failures,
            "emergency_stops": self._total_emergency_stops,
            "state": self.state.value,
        }

    def emergency_shutdown(self):
        self.state = ConvertState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，生成紧急停车意图")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 决策输出单元 (ad-ecc-13) 演示")
    print("=" * 70)

    unit = DecisionOutputUnit()
    unit.set_scene_query(lambda: SceneContext())
    unit.set_vehicle_state_query(lambda: VehicleState())
    unit.set_route_constraint_query(lambda: RouteConstraint())

    print_separator("STEP 1: 巡航方案转化")
    plan = OptimalPlan(
        plan_id="PLAN-A",
        action_sequence={"primary_action": "保持当前车道匀速巡航", "target_speed": 100.0, "target_lane": 2, "follow_time_gap": 2.0, "min_ttc": 3.0},
        decision_reason="常规巡航策略"
    )
    intent = unit.convert_to_intent(plan)
    if intent:
        print(f"  意图类型: {intent.intent_type.value}")
        print(f"  目标速度: {intent.target_speed_kmh} km/h")
        print(f"  约束参数: {intent.constraint_params}")

    print_separator("STEP 2: 超速截断")
    unit.set_route_constraint_query(lambda: RouteConstraint(speed_limit_kmh=120.0))
    plan2 = OptimalPlan(
        plan_id="PLAN-B",
        action_sequence={"primary_action": "高速巡航", "target_speed": 135.0, "target_lane": 1},
        decision_reason="高速通行"
    )
    intent2 = unit.convert_to_intent(plan2)
    if intent2:
        print(f"  目标速度: {intent2.target_speed_kmh} km/h (原始135, 截断至120)")

    print_separator("STEP 3: 紧急制动")
    plan3 = OptimalPlan(
        plan_id="PLAN-C",
        action_sequence={"primary_action": "紧急制动", "target_speed": 0.0, "is_emergency": True, "target_deceleration": 8.0},
        decision_reason="行人突然横穿"
    )
    intent3 = unit.convert_to_intent(plan3)
    if intent3:
        print(f"  意图类型: {intent3.intent_type.value}")
        print(f"  制动模式: {intent3.constraint_params.get('制动模式')}")
        print(f"  刹车灯闪烁: {intent3.constraint_params.get('刹车灯闪烁')}")

    print_separator("STEP 4: 紧急熔断")
    unit.emergency_shutdown()
    intent4 = unit.convert_to_intent(plan)
    if intent4:
        print(f"  意图类型: {intent4.intent_type.value}")
        print(f"  目标速度: {intent4.target_speed_kmh} km/h")
        print(f"  原因: {intent4.reason_label}")

    print(f"\n  统计: {unit.get_statistics()}")
    print("\n✅ 决策输出单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-13 决策输出单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = DecisionOutputUnit()
            u.set_scene_query(lambda: SceneContext())
            u.set_vehicle_state_query(lambda: VehicleState())
            u.set_route_constraint_query(lambda: RouteConstraint())
            return u

        # TC-13-01: 巡航方案正常转化
        print("\n[TC-13-01] 巡航方案正常转化")
        try:
            u = setup_unit()
            plan = OptimalPlan(
                plan_id="P1",
                action_sequence={"primary_action": "保持巡航", "target_speed": 100.0, "target_lane": 2, "follow_time_gap": 2.0, "min_ttc": 3.0},
                decision_reason="常规"
            )
            intent = u.convert_to_intent(plan)
            assert intent.intent_type == IntentType.CRUISE
            assert intent.target_speed_kmh == 100.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-13-02: 超速截断
        print("\n[TC-13-02] 超速自动截断")
        try:
            u = setup_unit()
            u.set_route_constraint_query(lambda: RouteConstraint(speed_limit_kmh=120.0))
            plan = OptimalPlan(
                plan_id="P2",
                action_sequence={"primary_action": "高速巡航", "target_speed": 135.0, "target_lane": 1},
                decision_reason="高速"
            )
            intent = u.convert_to_intent(plan)
            assert intent.target_speed_kmh == 120.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-13-03: 变道方案
        print("\n[TC-13-03] 变道方案转化")
        try:
            u = setup_unit()
            plan = OptimalPlan(
                plan_id="P3",
                action_sequence={"primary_action": "向左变道", "target_speed": 90.0, "target_lane": 1, "lane_change_direction": "左", "safety_gap_m": 3.5},
                decision_reason="超车"
            )
            intent = u.convert_to_intent(plan)
            assert intent.intent_type == IntentType.LANE_CHANGE
            assert "变道方向" in intent.constraint_params
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-13-04: 紧急制动
        print("\n[TC-13-04] 紧急制动方案")
        try:
            u = setup_unit()
            plan = OptimalPlan(
                plan_id="P4",
                action_sequence={"primary_action": "紧急制动", "target_speed": 0.0, "is_emergency": True, "target_deceleration": 8.0},
                decision_reason="行人横穿"
            )
            intent = u.convert_to_intent(plan)
            assert intent.intent_type == IntentType.BRAKE
            assert intent.constraint_params.get("制动模式") == "EMERGENCY"
            assert intent.constraint_params.get("刹车灯闪烁") == True
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-13-05: 校验失败使用兜底
        print("\n[TC-13-05] 校验失败使用上一帧有效意图兜底")
        try:
            u = setup_unit()
            # 先输入一个有效方案
            valid_plan = OptimalPlan(
                plan_id="P-valid",
                action_sequence={"primary_action": "保持巡航", "target_speed": 60.0, "target_lane": 1},
                decision_reason="有效"
            )
            valid_intent = u.convert_to_intent(valid_plan)
            # 再输入一个参数缺失的方案
            bad_plan = OptimalPlan(
                plan_id="P-bad",
                action_sequence={"primary_action": "巡航", "target_speed": -10.0, "target_lane": -1},
                decision_reason="无效"
            )
            bad_intent = u.convert_to_intent(bad_plan)
            assert bad_intent.intent_type == valid_intent.intent_type
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-13-06: 紧急熔断生成停车意图
        print("\n[TC-13-06] 紧急熔断生成停车意图")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            plan = OptimalPlan(
                plan_id="P6",
                action_sequence={"primary_action": "巡航", "target_speed": 100.0},
                decision_reason="常规"
            )
            intent = u.convert_to_intent(plan)
            assert intent.intent_type == IntentType.BRAKE
            assert intent.target_speed_kmh == 0.0
            assert intent.reason_label == "紧急熔断"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()