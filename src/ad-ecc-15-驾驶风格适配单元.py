#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-15
模块名称: 驾驶风格适配单元
所属分区: 五、决策输出与驾驶风格
核心职责: 依据用户设定的驾驶风格偏好（平顺舒适/标准通勤/高效通行），对决策输出单元
          生成的目标级行驶意图中的跟车时距、加减速特性、变道策略等参数进行个性化调整。
          确保自动驾驶行为符合用户期望的驾乘体验，同时所有调整均在法规与物理安全边界内。

依赖模块:
    ECC-13(决策输出单元，提供原始行驶意图),
    漏斗一(当前活跃子画像槽，读取用户风格设定),
    MLNF-Mem ad-32(风格匹配度V值计算单元，提供风格基准参数)
被依赖模块:
    ECC-14(标准化意图格式封装单元，消费适配后的行驶意图参数)

安全约束:
  S-01: 所有风格适配参数不得突破物理/法规硬约束下限（如跟车时距≥1.8s、制动减速度≤7m/s²）
  S-02: 紧急制动意图跳过风格适配，安全优先于舒适
  S-03: 泊车/特殊环境场景强制使用平顺参数，不受用户风格设定影响
  S-04: 用户风格偏好数据属于个人隐私，不参与云端同步或导出，仅存储于本地漏斗一子画像槽
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import copy


# ==================== 枚举定义 ====================

class DrivingStyle(Enum):
    COMFORT = "平顺舒适"
    STANDARD = "标准通勤"
    EFFICIENT = "高效通行"


class IntentType(Enum):
    CRUISE = "巡航"
    LANE_CHANGE = "变道"
    BRAKE = "制动"
    TURN = "转弯"
    PARK = "停车"
    CHARGING = "补能导航"


class AdapterState(Enum):
    NORMAL = "normal"
    UPDATING = "updating"
    PAUSED = "paused"


# ==================== 数据结构 ====================

@dataclass
class DrivingIntent:
    target_id: str = ""
    intent_type: IntentType = IntentType.CRUISE
    target_lane: int = 1
    target_speed_kmh: float = 0.0
    constraint_params: Dict[str, Any] = field(default_factory=dict)
    reason_label: str = ""
    timestamp: float = field(default_factory=time.time)
    source_plan_id: str = ""


@dataclass
class StyleBenchmark:
    style: DrivingStyle = DrivingStyle.STANDARD
    follow_time_gap_s: float = 2.0
    max_longitudinal_jerk_ms3: float = 3.0
    max_lateral_jerk_ms3: float = 2.0
    max_brake_decel_ms2: float = 3.5
    max_start_accel_ms2: float = 2.0
    turn_speed_ratio_limit: float = 0.7
    min_lane_change_gap_s: float = 2.5
    max_stop_jerk_ms3: float = 1.5


@dataclass
class PhysicalLimits:
    min_follow_time_gap_s: float = 1.8
    max_longitudinal_jerk_ms3: float = 5.0
    max_lateral_jerk_ms3: float = 3.0
    max_brake_decel_ms2: float = 7.0


@dataclass
class AdaptedIntent:
    original_intent: Optional[DrivingIntent] = None
    adjusted_params: Dict[str, Any] = field(default_factory=dict)
    style_mark: DrivingStyle = DrivingStyle.STANDARD
    adjustment_log: List[str] = field(default_factory=list)


# ==================== 主类定义 ====================

class DrivingStyleAdapter:

    STYLE_BENCHMARKS: Dict[DrivingStyle, StyleBenchmark] = {
        DrivingStyle.COMFORT: StyleBenchmark(
            style=DrivingStyle.COMFORT,
            follow_time_gap_s=2.5,
            max_longitudinal_jerk_ms3=2.0,
            max_lateral_jerk_ms3=1.5,
            max_brake_decel_ms2=2.5,
            max_start_accel_ms2=1.5,
            turn_speed_ratio_limit=0.5,
            min_lane_change_gap_s=3.0,
            max_stop_jerk_ms3=1.0,
        ),
        DrivingStyle.STANDARD: StyleBenchmark(
            style=DrivingStyle.STANDARD,
            follow_time_gap_s=2.0,
            max_longitudinal_jerk_ms3=3.0,
            max_lateral_jerk_ms3=2.0,
            max_brake_decel_ms2=3.5,
            max_start_accel_ms2=2.0,
            turn_speed_ratio_limit=0.7,
            min_lane_change_gap_s=2.5,
            max_stop_jerk_ms3=1.5,
        ),
        DrivingStyle.EFFICIENT: StyleBenchmark(
            style=DrivingStyle.EFFICIENT,
            follow_time_gap_s=1.8,
            max_longitudinal_jerk_ms3=3.5,
            max_lateral_jerk_ms3=2.5,
            max_brake_decel_ms2=4.0,
            max_start_accel_ms2=2.5,
            turn_speed_ratio_limit=0.8,
            min_lane_change_gap_s=2.0,
            max_stop_jerk_ms3=2.0,
        ),
    }

    def __init__(self):
        self.module_id = "ad-ecc-15"
        self.module_name = "驾驶风格适配单元"
        self.version = "V1.0"

        self.state = AdapterState.NORMAL
        self.current_style = DrivingStyle.STANDARD
        self.style_benchmark = self.STYLE_BENCHMARKS[DrivingStyle.STANDARD]
        self.physical_limits = PhysicalLimits()

        self._total_adapted = 0
        self._total_forced_by_law = 0
        self._total_skipped_emergency = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_user_style = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_user_style_query(self, callback):
        self._query_user_style = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主适配入口 ==========
    def adapt_intent(self, intent: DrivingIntent) -> AdaptedIntent:
        if self.state == AdapterState.PAUSED:
            self._log_event("PASSTHROUGH_EMERGENCY", {"intent_id": intent.target_id})
            return AdaptedIntent(
                original_intent=intent,
                adjusted_params=copy.deepcopy(intent.constraint_params),
                style_mark=self.current_style,
                adjustment_log=["紧急熔断，透传原始意图"]
            )

        if self._query_user_style:
            new_style = self._query_user_style()
            if new_style and new_style != self.current_style:
                self._switch_style(new_style)

        self._total_adapted += 1
        adjustment_log: List[str] = []
        adjusted_params = copy.deepcopy(intent.constraint_params)

        if intent.intent_type == IntentType.BRAKE and adjusted_params.get("制动模式") == "EMERGENCY":
            self._total_skipped_emergency += 1
            self._log_event("EMERGENCY_SKIPPED", {"intent_id": intent.target_id})
            return AdaptedIntent(
                original_intent=intent,
                adjusted_params=adjusted_params,
                style_mark=self.current_style,
                adjustment_log=["紧急制动，跳过风格适配"]
            )

        if intent.intent_type == IntentType.PARK:
            self._apply_park_comfort(adjusted_params, adjustment_log)
            adapted = AdaptedIntent(
                original_intent=intent,
                adjusted_params=adjusted_params,
                style_mark=DrivingStyle.COMFORT,
                adjustment_log=adjustment_log
            )
            self._publish_if_bus(adapted)
            return adapted

        if intent.intent_type == IntentType.CRUISE:
            self._adapt_cruise(intent, adjusted_params, adjustment_log)
        elif intent.intent_type == IntentType.LANE_CHANGE:
            self._adapt_lane_change(intent, adjusted_params, adjustment_log)
        elif intent.intent_type == IntentType.BRAKE:
            self._adapt_brake(intent, adjusted_params, adjustment_log)
        elif intent.intent_type == IntentType.TURN:
            self._adapt_turn(intent, adjusted_params, adjustment_log)

        adapted = AdaptedIntent(
            original_intent=intent,
            adjusted_params=adjusted_params,
            style_mark=self.current_style,
            adjustment_log=adjustment_log
        )

        self._publish_if_bus(adapted)
        return adapted

    # ========== 各意图适配逻辑 ==========
    def _adapt_cruise(self, intent: DrivingIntent, params: Dict[str, Any], log: List[str]):
        original_gap = params.get("跟车时距_s", self.style_benchmark.follow_time_gap_s)
        new_gap = max(original_gap, self.style_benchmark.follow_time_gap_s)
        new_gap = max(new_gap, self.physical_limits.min_follow_time_gap_s)
        if new_gap != original_gap:
            log.append(f"跟车时距: {original_gap}s → {new_gap}s")
            if new_gap == self.physical_limits.min_follow_time_gap_s:
                self._total_forced_by_law += 1
                log.append("  已强制设为法规下限")
        params["跟车时距_s"] = new_gap

        original_accel = params.get("最大加速度", self.style_benchmark.max_longitudinal_jerk_ms3)
        new_accel = min(original_accel, self.style_benchmark.max_longitudinal_jerk_ms3)
        new_accel = min(new_accel, self.physical_limits.max_longitudinal_jerk_ms3)
        params["最大加速度"] = new_accel
        if new_accel != original_accel:
            log.append(f"加速度上限: {original_accel} → {new_accel} m/s²")

    def _adapt_lane_change(self, intent: DrivingIntent, params: Dict[str, Any], log: List[str]):
        original_gap = params.get("安全间隙_m", self.style_benchmark.min_lane_change_gap_s)
        new_gap = max(original_gap, self.style_benchmark.min_lane_change_gap_s)
        params["安全间隙_m"] = new_gap
        if new_gap != original_gap:
            log.append(f"变道安全间隙: {original_gap}m → {new_gap}m")

        original_jerk = params.get("最大横向冲击度", self.style_benchmark.max_lateral_jerk_ms3)
        new_jerk = min(original_jerk, self.style_benchmark.max_lateral_jerk_ms3)
        new_jerk = min(new_jerk, self.physical_limits.max_lateral_jerk_ms3)
        params["最大横向冲击度"] = new_jerk
        if new_jerk != original_jerk:
            log.append(f"横向冲击度上限: {original_jerk} → {new_jerk} m/s³")

    def _adapt_brake(self, intent: DrivingIntent, params: Dict[str, Any], log: List[str]):
        original_decel = params.get("目标减速度", self.style_benchmark.max_brake_decel_ms2)
        new_decel = min(original_decel, self.style_benchmark.max_brake_decel_ms2)
        params["目标减速度"] = new_decel
        if new_decel != original_decel:
            log.append(f"制动减速度: {original_decel} → {new_decel} m/s²")

        if self.current_style == DrivingStyle.COMFORT:
            params["制动模式"] = "COMFORT"
        elif self.current_style == DrivingStyle.EFFICIENT:
            params["制动模式"] = "NORMAL"
        log.append(f"制动模式: {params.get('制动模式', 'NORMAL')}")

    def _adapt_turn(self, intent: DrivingIntent, params: Dict[str, Any], log: List[str]):
        speed_limit = params.get("路段限速", 60.0)
        if speed_limit <= 0:
            speed_limit = 60.0
        original_ratio = intent.target_speed_kmh / speed_limit
        style_limit = self.style_benchmark.turn_speed_ratio_limit
        if original_ratio > style_limit:
            new_speed = speed_limit * style_limit
            log.append(f"转弯车速: {intent.target_speed_kmh}km/h → {new_speed}km/h (车速比{original_ratio:.2f}>{style_limit})")
            intent.target_speed_kmh = new_speed
            params["目标速度"] = new_speed

    def _apply_park_comfort(self, params: Dict[str, Any], log: List[str]):
        comfort = self.STYLE_BENCHMARKS[DrivingStyle.COMFORT]
        params["最大加速度"] = min(params.get("最大加速度", comfort.max_longitudinal_jerk_ms3), comfort.max_longitudinal_jerk_ms3)
        params["最大横向冲击度"] = min(params.get("最大横向冲击度", comfort.max_lateral_jerk_ms3), comfort.max_lateral_jerk_ms3)
        log.append("泊车场景: 强制平顺参数")

    # ========== 风格切换 ==========
    def _switch_style(self, new_style: DrivingStyle):
        self.state = AdapterState.UPDATING
        self.current_style = new_style
        self.style_benchmark = self.STYLE_BENCHMARKS.get(new_style, self.STYLE_BENCHMARKS[DrivingStyle.STANDARD])
        self._log_event("STYLE_SWITCHED", {"new_style": new_style.value})
        self.state = AdapterState.NORMAL
        print(f"[{self.module_id}] 驾驶风格切换: {new_style.value}")

    # ========== 输出 ==========
    def _publish_if_bus(self, adapted: AdaptedIntent):
        if self._publish_to_bus:
            self._publish_to_bus("adapted_intent", adapted)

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
            "current_style": self.current_style.value,
            "total_adapted": self._total_adapted,
            "total_forced_by_law": self._total_forced_by_law,
            "total_skipped_emergency": self._total_skipped_emergency,
            "state": self.state.value,
        }

    def emergency_shutdown(self):
        self.state = AdapterState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，透传原始意图")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 驾驶风格适配单元 (ad-ecc-15) 演示")
    print("=" * 70)

    adapter = DrivingStyleAdapter()
    adapter.set_user_style_query(lambda: DrivingStyle.COMFORT)

    print_separator("STEP 1: 平顺舒适 - 巡航适配")
    intent = DrivingIntent(
        target_id="INT-001",
        intent_type=IntentType.CRUISE,
        target_speed_kmh=100.0,
        constraint_params={"跟车时距_s": 2.0, "最大加速度": 2.5, "路段限速": 120.0},
    )
    adapted = adapter.adapt_intent(intent)
    print(f"  风格: {adapted.style_mark.value}")
    print(f"  调整日志: {adapted.adjustment_log}")
    print(f"  适配后参数: 跟车时距={adapted.adjusted_params.get('跟车时距_s')}s")

    print_separator("STEP 2: 高效通行 - 跟车时距低于法规下限")
    adapter._switch_style(DrivingStyle.EFFICIENT)
    intent2 = DrivingIntent(
        target_id="INT-002",
        intent_type=IntentType.CRUISE,
        target_speed_kmh=100.0,
        constraint_params={"跟车时距_s": 1.5},
    )
    adapted2 = adapter.adapt_intent(intent2)
    print(f"  调整日志: {adapted2.adjustment_log}")
    print(f"  跟车时距: {adapted2.adjusted_params.get('跟车时距_s')}s (法规下限=1.8)")

    print_separator("STEP 3: 紧急制动跳过风格适配")
    intent3 = DrivingIntent(
        target_id="INT-003",
        intent_type=IntentType.BRAKE,
        constraint_params={"目标减速度": 8.0, "制动模式": "EMERGENCY"},
    )
    adapted3 = adapter.adapt_intent(intent3)
    print(f"  调整日志: {adapted3.adjustment_log}")

    print_separator("STEP 4: 泊车强制平顺")
    intent4 = DrivingIntent(
        target_id="INT-004",
        intent_type=IntentType.PARK,
        constraint_params={"最大加速度": 2.5},
    )
    adapted4 = adapter.adapt_intent(intent4)
    print(f"  风格标记: {adapted4.style_mark.value}")
    print(f"  调整日志: {adapted4.adjustment_log}")
    print(f"  最大加速度: {adapted4.adjusted_params.get('最大加速度')}")

    print_separator("STEP 5: 转弯速度适配（高效风格）")
    adapter._switch_style(DrivingStyle.EFFICIENT)
    intent5 = DrivingIntent(
        target_id="INT-005",
        intent_type=IntentType.TURN,
        target_speed_kmh=50.0,
        constraint_params={"路段限速": 60.0},
    )
    adapted5 = adapter.adapt_intent(intent5)
    print(f"  调整日志: {adapted5.adjustment_log}")
    print(f"  原意图速度: {adapted5.original_intent.target_speed_kmh}km/h → 适配后: {intent5.target_speed_kmh}km/h")

    print_separator("STEP 6: 紧急熔断透传")
    adapter.emergency_shutdown()
    intent6 = DrivingIntent(target_id="INT-006", intent_type=IntentType.CRUISE, target_speed_kmh=80.0)
    adapted6 = adapter.adapt_intent(intent6)
    print(f"  调整日志: {adapted6.adjustment_log}")

    print(f"\n  统计: {adapter.get_statistics()}")
    print("\n✅ 驾驶风格适配单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-15 驾驶风格适配单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_adapter(style=DrivingStyle.STANDARD):
            a = DrivingStyleAdapter()
            a.set_user_style_query(lambda: style)
            return a

        # TC-15-01: 平顺舒适适配巡航
        print("\n[TC-15-01] 平顺舒适适配巡航")
        try:
            ad = setup_adapter(DrivingStyle.COMFORT)
            intent = DrivingIntent(
                target_id="TC01",
                intent_type=IntentType.CRUISE,
                target_speed_kmh=100.0,
                constraint_params={"跟车时距_s": 2.0, "最大加速度": 2.5},
            )
            result = ad.adapt_intent(intent)
            assert result.adjusted_params["跟车时距_s"] >= 2.5
            assert result.adjusted_params["最大加速度"] <= 2.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-15-02: 法规下限强制
        print("\n[TC-15-02] 跟车时距低于法规下限被强制提升")
        try:
            ad = setup_adapter(DrivingStyle.EFFICIENT)
            intent = DrivingIntent(
                target_id="TC02",
                intent_type=IntentType.CRUISE,
                constraint_params={"跟车时距_s": 1.5},
            )
            result = ad.adapt_intent(intent)
            assert result.adjusted_params["跟车时距_s"] >= 1.8
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-15-03: 紧急制动跳过
        print("\n[TC-15-03] 紧急制动跳过风格适配")
        try:
            ad = setup_adapter(DrivingStyle.COMFORT)
            intent = DrivingIntent(
                target_id="TC03",
                intent_type=IntentType.BRAKE,
                constraint_params={"目标减速度": 8.0, "制动模式": "EMERGENCY"},
            )
            result = ad.adapt_intent(intent)
            assert "跳过风格适配" in result.adjustment_log[0]
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-15-04: 高效通行转弯适配（验证主字段更新）
        print("\n[TC-15-04] 高效通行转弯车速受限（验证 target_speed_kmh 更新）")
        try:
            ad = setup_adapter(DrivingStyle.EFFICIENT)
            intent = DrivingIntent(
                target_id="TC04",
                intent_type=IntentType.TURN,
                target_speed_kmh=50.0,
                constraint_params={"路段限速": 60.0},
            )
            result = ad.adapt_intent(intent)
            assert intent.target_speed_kmh <= 48.0, f"主字段应更新，实际{intent.target_speed_kmh}"
            assert result.adjusted_params.get("目标速度", intent.target_speed_kmh) <= 48.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-15-05: 泊车强制平顺
        print("\n[TC-15-05] 泊车场景强制平顺参数（引用 COMFORT 基准）")
        try:
            ad = setup_adapter(DrivingStyle.EFFICIENT)
            intent = DrivingIntent(
                target_id="TC05",
                intent_type=IntentType.PARK,
                constraint_params={"最大加速度": 2.5},
            )
            result = ad.adapt_intent(intent)
            comfort_benchmark = ad.STYLE_BENCHMARKS[DrivingStyle.COMFORT]
            assert result.adjusted_params["最大加速度"] <= comfort_benchmark.max_longitudinal_jerk_ms3
            assert result.style_mark == DrivingStyle.COMFORT
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-15-06: 紧急熔断透传
        print("\n[TC-15-06] 紧急熔断透传原始意图")
        try:
            ad = setup_adapter(DrivingStyle.COMFORT)
            ad.emergency_shutdown()
            intent = DrivingIntent(target_id="TC06", intent_type=IntentType.CRUISE, target_speed_kmh=80.0)
            result = ad.adapt_intent(intent)
            assert "透传原始意图" in result.adjustment_log[0]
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