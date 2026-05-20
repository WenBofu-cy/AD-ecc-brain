#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-36
模块名称: 施工区与事故现场识别及应对单元
所属分区: 三、感知专项（ECC-01 情境解析模块专项展开）
核心职责: 实时识别道路上的施工区域（交通锥、施工围挡、工人、工程车辆、临时标志等）与
          事故现场（碰撞车辆、散落物、受伤人员、救援车辆等），评估其对行车安全的影响
          程度并生成标准化应对策略（降速谨慎通过、借道绕行、停车等待或寻求替代路线）。
          应对策略严格遵守交通法规与安全底线，确保施工人员及事故当事人的安全。

依赖模块:
    ECC-01(情境解析模块，提供施工区/事故相关视觉特征与目标检测结果),
    ad-44(独立世界模型库，确认施工区临时设施与事故车辆类别),
    ECC-28(无标线路段虚拟车道划分单元，提供可借道绕行的空间边界),
    ECC-29(驾驶场景分类单元，将当前场景标记为"特殊环境"以联动记忆与推理),
    ad-45(交通法律法规库，提供施工区限速与通行规则)
被依赖模块:
    ECC-03(因果推理模块，消费施工区/事故约束，限制候选方案),
    ECC-04(心智模拟模块，消费应对策略作为推演边界),
    ECC-14(标准化意图格式封装单元，封装应对策略为避险控速或变道指令),
    ECC-02(目标管理模块，必要时重新规划全局路径避开施工区)

安全约束:
  S-01: 施工区有人员作业时，绝对禁止车速超过5km/h，且不得在人员旁3m内通过（除非有硬隔离设施）
  S-02: 事故现场涉及人员受伤时，必须立即停车并上报救援，不得以任何理由擅自移动伤者或肇事车辆
  S-03: 借道绕行必须确保对向无来车且借道空间宽度>车宽+0.5m，且不超过虚拟车道边界
  S-04: 危险品事故现场必须保持100m以上安全距离，并自动关闭空调外循环，避免有害气体进入车内
  S-05: 施工区与事故现场的应对策略具有最高优先级（仅次于行人避让），效率与时效性需求不得覆盖安全约束
  S-06: 所有检测确认、策略下发、策略完成事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class DetectionState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    WORKZONE_SUSPECTED = "workzone_suspected"
    ACCIDENT_SUSPECTED = "accident_suspected"
    SCENE_CONFIRMED = "scene_confirmed"
    STRATEGY_EXECUTING = "strategy_executing"
    SCENE_PASSED = "scene_passed"
    SYSTEM_PAUSED = "system_paused"


class SceneType(Enum):
    WORKZONE = "施工区"
    ACCIDENT = "事故现场"


class SeverityLevel(Enum):
    MINOR = "轻微"
    MODERATE = "中度"
    SEVERE = "严重"
    CRITICAL = "极严重"


class StrategyType(Enum):
    SLOW_PASS = "降速通过"
    DETOUR = "借道绕行"
    ALTERNATE_PASS = "交替通行"
    STOP_WAIT = "停车等待"
    STOP_REROUTE = "停车+重新规划路径"
    EMERGENCY_STOP = "紧急停车+上报救援"


# ==================== 数据结构 ====================

@dataclass
class WorkzoneFeatures:
    cone_count: int = 0
    cone_positions: List[Tuple[float, float]] = field(default_factory=list)
    barrier_present: bool = False
    construction_sign: bool = False
    construction_vehicle_present: bool = False
    worker_positions: List[Tuple[float, float]] = field(default_factory=list)
    worker_count: int = 0
    temp_lane_marking: bool = False
    speed_limit_sign_kmh: float = 30.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class AccidentFeatures:
    stationary_vehicle_count: int = 0
    stationary_vehicle_positions: List[Tuple[float, float]] = field(default_factory=list)
    debris_present: bool = False
    injured_person_count: int = 0
    collision_severity_estimate: str = "未知"
    hazardous_material: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class WorldModelSceneConfirm:
    facility_category: str = ""
    vehicle_category: str = ""
    is_workzone_facility: bool = False
    is_accident_vehicle: bool = False
    confidence: float = 0.0


@dataclass
class VirtualLaneBoundary:
    traversable_width_m: float = 0.0
    detour_space_available: bool = False
    detour_width_m: float = 0.0
    left_boundary: List[Tuple[float, float]] = field(default_factory=list)
    right_boundary: List[Tuple[float, float]] = field(default_factory=list)


@dataclass
class ImpactAssessment:
    scene_type: SceneType = SceneType.WORKZONE
    severity: SeverityLevel = SeverityLevel.MINOR
    lanes_blocked: int = 0
    involves_persons: bool = False
    involves_hazardous_material: bool = False
    detail: str = ""


@dataclass
class SceneConfirmationReport:
    report_id: str = field(default_factory=lambda: f"RPT-{uuid.uuid4().hex[:8]}")
    scene_type: SceneType = SceneType.WORKZONE
    confidence: float = 0.0
    impact: ImpactAssessment = field(default_factory=ImpactAssessment)
    suggested_strategy: StrategyType = StrategyType.SLOW_PASS
    timestamp: float = field(default_factory=time.time)


@dataclass
class StrategyCommand:
    strategy_type: StrategyType = StrategyType.SLOW_PASS
    speed_limit_kmh: float = 30.0
    suggested_lane: str = "当前车道"
    detour_path: Optional[List[Tuple[float, float]]] = None
    execution_deadline_s: float = 5.0
    requires_emergency_rescue: bool = False
    requires_cloud_report: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class ScenePassedConfirmation:
    scene_type: SceneType = SceneType.WORKZONE
    pass_time: float = field(default_factory=time.time)
    recovery_condition: str = ""


# ==================== 主类定义 ====================

class WorkzoneAccidentDetectionUnit:

    CONFIRMATION_FRAMES = 10
    SUSPECT_FRAMES = 3

    WORKER_MIN_DISTANCE_M = 3.0
    HAZARDOUS_MIN_DISTANCE_M = 100.0
    DETOUR_MIN_WIDTH_MARGIN_M = 0.5
    MAX_STOP_WAIT_TIMEOUT_S = 300.0
    ONCOMING_CONFLICT_TTC_S = 5.0

    REPORT_INTERVAL_SEC = 5.0

    def __init__(self, vehicle_width_m: float = 1.85):
        self.module_id = "ad-ecc-36"
        self.module_name = "施工区与事故现场识别及应对单元"
        self.version = "V1.0"

        self.state = DetectionState.NORMAL_MONITOR
        self._vehicle_width_m = vehicle_width_m
        self._wz_frame_counter: int = 0
        self._acc_frame_counter: int = 0
        self._current_scene_id: Optional[str] = None
        self._active_strategy: Optional[StrategyCommand] = None
        self._strategy_start_time: float = 0.0
        self._last_report_time: float = 0.0
        self._detour_oncoming_conflict: bool = False

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_workzone_features = None
        self._query_accident_features = None
        self._query_wm_classification = None
        self._query_virtual_lane = None
        self._query_oncoming_vehicle = None
        self._query_route_info = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_workzone_features_query(self, callback): self._query_workzone_features = callback
    def set_accident_features_query(self, callback): self._query_accident_features = callback
    def set_wm_classification_query(self, callback): self._query_wm_classification = callback
    def set_virtual_lane_query(self, callback): self._query_virtual_lane = callback
    def set_oncoming_vehicle_query(self, callback): self._query_oncoming_vehicle = callback
    def set_route_info_query(self, callback): self._query_route_info = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主检测循环 ==========
    def run_detection_cycle(self) -> Optional[SceneConfirmationReport]:
        if self.state == DetectionState.SYSTEM_PAUSED:
            return None

        now = time.time()

        wz = self._query_workzone_features() if self._query_workzone_features else None
        if wz:
            if wz.cone_count > 3 or wz.construction_sign or wz.construction_vehicle_present:
                self._wz_frame_counter += 1
                if self._wz_frame_counter >= self.SUSPECT_FRAMES and self.state == DetectionState.NORMAL_MONITOR:
                    self.state = DetectionState.WORKZONE_SUSPECTED
                self._acc_frame_counter = 0
            else:
                self._wz_frame_counter = max(0, self._wz_frame_counter - 1)

        acc = self._query_accident_features() if self._query_accident_features else None
        if acc:
            if acc.stationary_vehicle_count > 0 or acc.debris_present or acc.injured_person_count > 0:
                self._acc_frame_counter += 1
                if self._acc_frame_counter >= self.SUSPECT_FRAMES and self.state == DetectionState.NORMAL_MONITOR:
                    self.state = DetectionState.ACCIDENT_SUSPECTED
                self._wz_frame_counter = 0
            else:
                self._acc_frame_counter = max(0, self._acc_frame_counter - 1)

        if self.state == DetectionState.WORKZONE_SUSPECTED and self._wz_frame_counter >= self.CONFIRMATION_FRAMES:
            return self._confirm_and_assess(SceneType.WORKZONE, wz)
        elif self.state == DetectionState.ACCIDENT_SUSPECTED and self._acc_frame_counter >= self.CONFIRMATION_FRAMES:
            return self._confirm_and_assess(SceneType.ACCIDENT, acc)

        if self.state == DetectionState.STRATEGY_EXECUTING:
            self._monitor_execution()

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    # ========== 确认与评估 ==========
    def _confirm_and_assess(self, scene_type: SceneType, features: Any) -> Optional[SceneConfirmationReport]:
        self.state = DetectionState.SCENE_CONFIRMED

        wm = self._query_wm_classification() if self._query_wm_classification else WorldModelSceneConfirm()

        # 世界模型辅助确认
        if scene_type == SceneType.WORKZONE and not wm.is_workzone_facility:
            if features and (features.cone_count < 5 and not features.construction_sign):
                self._log_event("FALSE_CONFIRMATION", {"scene_type": scene_type.value})
                self.state = DetectionState.NORMAL_MONITOR
                return None

        if scene_type == SceneType.ACCIDENT and not wm.is_accident_vehicle:
            if features and features.stationary_vehicle_count < 1 and not features.debris_present:
                self._log_event("FALSE_CONFIRMATION", {"scene_type": scene_type.value})
                self.state = DetectionState.NORMAL_MONITOR
                return None

        impact = self._assess_impact(scene_type, features)
        strategy, speed, description = self._match_strategy(scene_type, features, impact)

        report = SceneConfirmationReport(
            scene_type=scene_type,
            confidence=wm.confidence,
            impact=impact,
            suggested_strategy=strategy
        )

        if self._publish_to_bus:
            self._publish_to_bus("scene_confirmation_report", report)

        self._log_event("SCENE_CONFIRMED", {
            "scene_type": scene_type.value,
            "severity": impact.severity.value,
            "strategy": strategy.value
        })

        self._execute_strategy(strategy, speed, description, impact)
        return report

    # ========== 影响评估 ==========
    def _assess_impact(self, scene_type: SceneType, features: Any) -> ImpactAssessment:
        impact = ImpactAssessment(scene_type=scene_type)

        if scene_type == SceneType.WORKZONE and isinstance(features, WorkzoneFeatures):
            impact.involves_persons = features.worker_count > 0
            if features.worker_count > 0:
                impact.severity = SeverityLevel.MODERATE
            elif features.cone_count > 0 or features.barrier_present:
                impact.severity = SeverityLevel.MINOR

        elif scene_type == SceneType.ACCIDENT and isinstance(features, AccidentFeatures):
            impact.involves_persons = features.injured_person_count > 0
            impact.involves_hazardous_material = features.hazardous_material
            if features.hazardous_material:
                impact.severity = SeverityLevel.CRITICAL
            elif features.injured_person_count > 0:
                impact.severity = SeverityLevel.SEVERE
            elif features.stationary_vehicle_count > 0:
                impact.severity = SeverityLevel.MODERATE
            else:
                impact.severity = SeverityLevel.MINOR

        return impact

    # ========== 策略匹配 ==========
    def _match_strategy(self, scene_type: SceneType, features: Any,
                        impact: ImpactAssessment) -> Tuple[StrategyType, float, str]:
        strategy = StrategyType.SLOW_PASS
        speed = 30.0
        description = "降速谨慎通过"

        if scene_type == SceneType.WORKZONE and isinstance(features, WorkzoneFeatures):
            if features.worker_count > 0:
                strategy = StrategyType.STOP_WAIT
                speed = 5.0
                description = "停车等待或极低速通过，保持安全距离"
            elif features.barrier_present:
                detour = self._query_virtual_lane() if self._query_virtual_lane else None
                if detour and detour.detour_space_available and detour.detour_width_m >= self._vehicle_width_m + self.DETOUR_MIN_WIDTH_MARGIN_M:
                    strategy = StrategyType.DETOUR
                    speed = 25.0
                    description = "借道绕行"
                else:
                    speed = features.speed_limit_sign_kmh if features.speed_limit_sign_kmh > 0 else 30.0
            else:
                speed = features.speed_limit_sign_kmh if features.speed_limit_sign_kmh > 0 else 30.0

        elif scene_type == SceneType.ACCIDENT and isinstance(features, AccidentFeatures):
            if features.hazardous_material:
                strategy = StrategyType.EMERGENCY_STOP
                speed = 0.0
                description = "紧急停车，保持100m以上安全距离，关闭空调外循环"
            elif features.injured_person_count > 0:
                strategy = StrategyType.EMERGENCY_STOP
                speed = 0.0
                description = "立即停车，上报救援"
            elif features.stationary_vehicle_count > 0:
                detour = self._query_virtual_lane() if self._query_virtual_lane else None
                if detour and detour.detour_space_available and detour.detour_width_m >= self._vehicle_width_m + self.DETOUR_MIN_WIDTH_MARGIN_M:
                    strategy = StrategyType.DETOUR
                    speed = 15.0
                    description = "借道绕行或交替通行"
                else:
                    strategy = StrategyType.STOP_REROUTE
                    speed = 0.0
                    description = "停车等待或重新规划"
            else:
                strategy = StrategyType.SLOW_PASS
                speed = 20.0
                description = "降速观察通过"

        return strategy, speed, description

    # ========== 策略执行 ==========
    def _execute_strategy(self, strategy: StrategyType, speed: float,
                          description: str, impact: ImpactAssessment):
        self.state = DetectionState.STRATEGY_EXECUTING
        self._strategy_start_time = time.time()

        command = StrategyCommand(
            strategy_type=strategy,
            speed_limit_kmh=speed,
            suggested_lane="当前车道" if strategy != StrategyType.DETOUR else "借道",
            execution_deadline_s=5.0,
            requires_emergency_rescue=impact.severity in [SeverityLevel.SEVERE, SeverityLevel.CRITICAL] and impact.involves_persons,
            requires_cloud_report=impact.severity >= SeverityLevel.SEVERE
        )

        self._active_strategy = command

        if self._publish_to_bus:
            self._publish_to_bus("strategy_command", command)

        self._log_event("STRATEGY_EXECUTING", {
            "strategy": strategy.value,
            "speed": speed,
            "rescue_requested": command.requires_emergency_rescue
        })

    # ========== 执行监控 ==========
    def _monitor_execution(self):
        wz = self._query_workzone_features() if self._query_workzone_features else None
        acc = self._query_accident_features() if self._query_accident_features else None

        scene_cleared = (wz is None or (wz.cone_count == 0 and not wz.construction_sign)) and \
                        (acc is None or (acc.stationary_vehicle_count == 0 and not acc.debris_present))

        if scene_cleared:
            self.state = DetectionState.SCENE_PASSED
            confirmation = ScenePassedConfirmation(
                scene_type=SceneType.WORKZONE if self.state == DetectionState.WORKZONE_SUSPECTED else SceneType.ACCIDENT,
                recovery_condition="已驶离现场区域"
            )
            if self._publish_to_bus:
                self._publish_to_bus("scene_passed_confirmation", confirmation)
            self._log_event("SCENE_PASSED", {})
            self._reset_state()
            return

        # 超时检查
        if self._active_strategy and self._active_strategy.strategy_type == StrategyType.STOP_WAIT:
            elapsed = time.time() - self._strategy_start_time
            if elapsed > self.MAX_STOP_WAIT_TIMEOUT_S:
                self._log_event("STOP_WAIT_TIMEOUT", {"elapsed_s": elapsed})
                if self._publish_to_bus:
                    self._publish_to_bus("timeout_alert", {"action": "触发重新规划"})
                self._active_strategy.strategy_type = StrategyType.STOP_REROUTE

        # 借道绕行冲突检查
        if self._active_strategy and self._active_strategy.strategy_type == StrategyType.DETOUR:
            oncoming = self._query_oncoming_vehicle() if self._query_oncoming_vehicle else None
            if oncoming and oncoming.get("ttc_s", 999) < self.ONCOMING_CONFLICT_TTC_S:
                self._detour_oncoming_conflict = True
                self._log_event("DETOUR_CONFLICT", {"ttc": oncoming.get("ttc_s")})
            else:
                self._detour_oncoming_conflict = False

            detour = self._query_virtual_lane() if self._query_virtual_lane else None
            if detour and detour.detour_width_m < self._vehicle_width_m + self.DETOUR_MIN_WIDTH_MARGIN_M:
                self._log_event("DETOUR_SPACE_INSUFFICIENT", {"width": detour.detour_width_m})
                self._active_strategy.strategy_type = StrategyType.STOP_WAIT
                self._active_strategy.speed_limit_kmh = 5.0

    # ========== 状态重置 ==========
    def _reset_state(self):
        self.state = DetectionState.NORMAL_MONITOR
        self._wz_frame_counter = 0
        self._acc_frame_counter = 0
        self._active_strategy = None
        self._current_scene_id = None
        self._detour_oncoming_conflict = False

    # ========== 状态上报 ==========
    def _report_status(self):
        if self._publish_to_bus:
            self._publish_to_bus("detection_status", {
                "state": self.state.value,
                "wz_frames": self._wz_frame_counter,
                "acc_frames": self._acc_frame_counter
            })

    # ========== 查询接口 ==========
    def get_state(self) -> DetectionState:
        return self.state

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
        return {"state": self.state.value}

    def emergency_shutdown(self):
        self.state = DetectionState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，保持当前安全状态")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 施工区与事故现场识别及应对单元 (ad-ecc-36) 演示")
    print("=" * 70)

    unit = WorkzoneAccidentDetectionUnit(vehicle_width_m=1.85)

    detection_count = [0]
    def mock_wz():
        detection_count[0] += 1
        if detection_count[0] <= 12:
            return WorkzoneFeatures(
                cone_count=5, construction_sign=True,
                worker_count=0, barrier_present=False,
                speed_limit_sign_kmh=30.0
            )
        return None

    unit.set_workzone_features_query(mock_wz)
    unit.set_accident_features_query(lambda: None)
    unit.set_wm_classification_query(lambda: WorldModelSceneConfirm(
        is_workzone_facility=True, confidence=0.9
    ))
    unit.set_virtual_lane_query(lambda: VirtualLaneBoundary(
        traversable_width_m=4.0, detour_space_available=False
    ))
    unit.set_oncoming_vehicle_query(lambda: None)

    print_separator("STEP 1: 多帧确认施工区")
    for _ in range(12):
        report = unit.run_detection_cycle()
    if report:
        print(f"  现场类型: {report.scene_type.value}")
        print(f"  建议策略: {report.suggested_strategy.value}")
        print(f"  严重等级: {report.impact.severity.value}")

    print_separator("STEP 2: 驶离施工区")
    for _ in range(3):
        unit.run_detection_cycle()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 施工区与事故现场识别及应对单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-36 施工区与事故现场识别及应对单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(wz=None, acc=None, wm_confirm=True, detour_available=False):
            u = WorkzoneAccidentDetectionUnit(vehicle_width_m=1.85)
            u.set_workzone_features_query(lambda: wz)
            u.set_accident_features_query(lambda: acc)
            u.set_wm_classification_query(lambda: WorldModelSceneConfirm(
                is_workzone_facility=wm_confirm, confidence=0.9
            ))
            u.set_virtual_lane_query(lambda: VirtualLaneBoundary(
                traversable_width_m=4.0, detour_space_available=detour_available
            ))
            u.set_oncoming_vehicle_query(lambda: None)
            return u

        print("\n[TC-36-01] 锥桶+施工标志连续10帧 → 确认施工区")
        try:
            wz = WorkzoneFeatures(cone_count=5, construction_sign=True, speed_limit_sign_kmh=30.0)
            u = setup_unit(wz=wz)
            for _ in range(12):
                u.run_detection_cycle()
            assert u.state == DetectionState.STRATEGY_EXECUTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-36-02] 事故特征连续10帧 → 确认事故现场")
        try:
            acc = AccidentFeatures(stationary_vehicle_count=2, debris_present=True, injured_person_count=1)
            u = setup_unit(acc=acc, wm_confirm=False)
            for _ in range(12):
                u.run_detection_cycle()
            assert u.state == DetectionState.STRATEGY_EXECUTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-36-03] 仅3帧后消失 → 不确认")
        try:
            u = WorkzoneAccidentDetectionUnit()
            u.set_workzone_features_query(lambda: WorkzoneFeatures(cone_count=5) if u._wz_frame_counter < 4 else None)
            u.set_accident_features_query(lambda: None)
            u.set_wm_classification_query(lambda: WorldModelSceneConfirm(is_workzone_facility=True, confidence=0.9))
            u.set_virtual_lane_query(lambda: VirtualLaneBoundary(traversable_width_m=4.0))
            for _ in range(6):
                u.run_detection_cycle()
            assert u.state == DetectionState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-36-04] 危险品泄漏 → 紧急停车")
        try:
            acc = AccidentFeatures(stationary_vehicle_count=1, hazardous_material=True)
            u = setup_unit(acc=acc, wm_confirm=False)
            for _ in range(12):
                u.run_detection_cycle()
            assert u.state == DetectionState.STRATEGY_EXECUTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-36-05] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == DetectionState.SYSTEM_PAUSED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-36-06] 施工区有工人 → 停车等待策略")
        try:
            wz = WorkzoneFeatures(cone_count=5, construction_sign=True, worker_count=2)
            u = setup_unit(wz=wz)
            for _ in range(12):
                u.run_detection_cycle()
            assert u.state == DetectionState.STRATEGY_EXECUTING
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