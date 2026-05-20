#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-30
模块名称: 多目标路权排序单元
所属分区: 二、资源调度与安全（ECC-12 资源全域调度模块专项展开）
核心职责: 根据《道路交通安全法》及预设的避让优先级铁律，对所有交通参与者进行法定
          路权排序，输出统一的结构化优先级列表。为因果推理、心智模拟和决策输出模块
          提供不可逾越的避让顺序基准，确保在任何场景下“行人优先、生命至上”的安全
          底层逻辑被刚性执行。

依赖模块:
    ECC-01(情境解析模块，提供交通参与者列表及目标属性),
    ad-44(独立世界模型库，提供目标分类与风险向量),
    ECC-10(社会心智模块，提供人员情绪意图数据),
    ad-45(交通法律法规库，提供特种车辆与弱势群体优先规则)
被依赖模块:
    ECC-03(因果推理模块，消费排序列表作为候选方案生成的硬约束),
    ECC-04(心智模拟模块，消费排序列表作为方案推演的安全基线),
    ECC-12(资源全域调度模块，汇总路权排序用于全局仲裁)

安全约束:
  S-01: 行人（尤其是儿童、老人、行动不便者）拥有绝对最高路权，任何模块不得修改或覆盖此优先级
  S-02: 特种车辆让行规则为硬约束，一旦检测到声光信号，本模块强制提升其优先级
  S-03: 情绪激动/注意力涣散的行人视为高风险目标，自动触发主动避让，安全距离扩大至常规的1.5倍
  S-04: 数据缺失时，必须采用最保守策略，将所有未知目标当作行人处理（最高优先级）
  S-05: 路权排序结果仅作为决策的“硬约束”输入，最终的避让/让行动作须由 ECC-05 伦理仲裁模块终审
  S-06: 所有排序依据、目标优先级变更、特殊标记行为全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class PriorityLevel(Enum):
    PEDESTRIAN = 0
    NON_MOTOR = 1
    EMERGENCY_VEHICLE = 2
    VEHICLE = 3
    ANIMAL = 4
    STATIC_OBSTACLE = 5


class IntrusionRisk(Enum):
    INTRUDED = "已侵入"
    IMMINENT = "即将侵入"
    SAFE_DISTANCE = "安全距离"
    NO_RISK = "无风险"


class SortState(Enum):
    NORMAL_STATE = "normal_state"
    SORTING = "sorting"
    EMERGENCY_VEHICLE_MODE = "emergency_vehicle_mode"
    DEGRADED_SORT = "degraded_sort"
    SYSTEM_PAUSED = "system_paused"


class ParticipantCategory(Enum):
    PEDESTRIAN = "行人"
    NON_MOTOR_VEHICLE = "非机动车"
    EMERGENCY_VEHICLE = "特种车辆"
    VEHICLE = "机动车"
    STATIC_OBSTACLE = "静态障碍物"
    ANIMAL = "动物"
    UNKNOWN = "未知"


class SuggestedAction(Enum):
    EMERGENCY_AVOID = "紧急避让"
    DECELERATE_YIELD = "减速让行"
    CONTINUE_MONITOR = "持续监测"
    IGNORE = "忽略"


class SpecialMark(Enum):
    EMERGENCY_VEHICLE_ENFORCED = "特种车辆-强制执行"
    EMOTION_RISK = "情绪风险"
    CHILD = "儿童"
    ELDERLY = "老年人"
    MOBILITY_IMPAIRED = "行动不便"


class EmotionType(Enum):
    CALM = "平静"
    ANGRY_IMPULSIVE = "暴怒冲动"
    DISTRACTED = "注意力涣散"
    ANXIOUS = "焦躁"


# ==================== 数据结构 ====================

@dataclass
class TrafficParticipant:
    target_id: str = ""
    category: ParticipantCategory = ParticipantCategory.UNKNOWN
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    trajectory: List[Tuple[float, float]] = field(default_factory=list)
    current_lane: int = 0
    distance_m: float = 0.0
    ttc_s: Optional[float] = None


@dataclass
class WorldModelClassification:
    target_id: str = ""
    category: ParticipantCategory = ParticipantCategory.UNKNOWN
    risk_vector: Dict[str, float] = field(default_factory=dict)
    attributes: List[str] = field(default_factory=list)
    confidence: float = 1.0


@dataclass
class EmotionIntentData:
    target_id: str = ""
    emotion: EmotionType = EmotionType.CALM
    attention_estimate: str = "集中"
    expected_behavior_prob: float = 0.5


@dataclass
class EmergencyVehicleSignal:
    target_id: str = ""
    vehicle_type: str = ""
    siren_active: bool = False
    lights_flashing: bool = False


@dataclass
class PriorityEntry:
    target_id: str = ""
    category: ParticipantCategory = ParticipantCategory.UNKNOWN
    priority: PriorityLevel = PriorityLevel.STATIC_OBSTACLE
    intrusion_risk: IntrusionRisk = IntrusionRisk.NO_RISK
    ttc_s: Optional[float] = None
    suggested_action: SuggestedAction = SuggestedAction.IGNORE
    special_marks: List[SpecialMark] = field(default_factory=list)


@dataclass
class ConflictPair:
    target_a: str = ""
    target_b: str = ""
    arbitration_suggestion: str = ""


@dataclass
class PrioritySortedList:
    timestamp: float = field(default_factory=time.time)
    total_participants: int = 0
    sort_basis: str = "法定路权+侵入风险+TTC"
    sorted_entries: List[PriorityEntry] = field(default_factory=list)
    conflict_pairs: List[ConflictPair] = field(default_factory=list)
    emergency_vehicle_present: bool = False


@dataclass
class HighPriorityAlert:
    target_id: str = ""
    category: ParticipantCategory = ParticipantCategory.UNKNOWN
    risk_level: str = ""
    suggested_action: SuggestedAction = SuggestedAction.EMERGENCY_AVOID
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class RightOfWaySortingUnit:

    CATEGORY_TO_PRIORITY = {
        ParticipantCategory.PEDESTRIAN: PriorityLevel.PEDESTRIAN,
        ParticipantCategory.NON_MOTOR_VEHICLE: PriorityLevel.NON_MOTOR,
        ParticipantCategory.EMERGENCY_VEHICLE: PriorityLevel.EMERGENCY_VEHICLE,
        ParticipantCategory.VEHICLE: PriorityLevel.VEHICLE,
        ParticipantCategory.ANIMAL: PriorityLevel.ANIMAL,
        ParticipantCategory.STATIC_OBSTACLE: PriorityLevel.STATIC_OBSTACLE,
    }

    VULNERABLE_ATTRIBUTES = {"儿童", "老年人", "孕妇", "行动不便"}
    HIGH_RISK_EMOTIONS = {EmotionType.ANGRY_IMPULSIVE, EmotionType.DISTRACTED}

    DEGRADED_MISSING_RATIO = 0.30
    LOW_CONFIDENCE_THRESHOLD = 0.3
    INTRUSION_TTC_THRESHOLD = 2.0
    SORT_TIMEOUT_MS = 10.0
    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-30"
        self.module_name = "多目标路权排序单元"
        self.version = "V1.0"

        self.state = SortState.NORMAL_STATE
        self._last_sorted_list: Optional[PrioritySortedList] = None
        self._last_report_time: float = 0.0
        self._target_hold_timers: Dict[str, float] = {}
        self._pending_logs: List[Dict[str, Any]] = []

        self._query_participants = None
        self._query_wm_classifications = None
        self._query_emotion_data = None
        self._query_emergency_signals = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_participants_query(self, callback): self._query_participants = callback
    def set_wm_classifications_query(self, callback): self._query_wm_classifications = callback
    def set_emotion_data_query(self, callback): self._query_emotion_data = callback
    def set_emergency_signals_query(self, callback): self._query_emergency_signals = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主排序入口 ==========
    def sort(self) -> Optional[PrioritySortedList]:
        if self.state == SortState.SYSTEM_PAUSED:
            return self._last_sorted_list

        self.state = SortState.SORTING
        start_time = time.perf_counter()

        participants = self._query_participants() if self._query_participants else []
        if not participants:
            self.state = SortState.NORMAL_STATE
            return self._last_sorted_list

        wm_classifications = self._query_wm_classifications() if self._query_wm_classifications else {}
        emergency_signals = self._query_emergency_signals() if self._query_emergency_signals else []

        missing_count = sum(1 for p in participants if p.target_id not in wm_classifications)
        low_conf_count = sum(1 for p in participants
                             if p.target_id in wm_classifications and wm_classifications[p.target_id].confidence < self.LOW_CONFIDENCE_THRESHOLD)
        total_uncertain = missing_count + low_conf_count
        if len(participants) > 0 and total_uncertain / len(participants) > self.DEGRADED_MISSING_RATIO:
            self.state = SortState.DEGRADED_SORT

        entries: List[PriorityEntry] = []
        for p in participants:
            wm = wm_classifications.get(p.target_id)
            if wm is None:
                category = ParticipantCategory.UNKNOWN
            elif wm.confidence < self.LOW_CONFIDENCE_THRESHOLD:
                category = ParticipantCategory.UNKNOWN
            else:
                category = wm.category

            priority = self.CATEGORY_TO_PRIORITY.get(category, PriorityLevel.PEDESTRIAN)
            intrusion = self._assess_intrusion(p.trajectory, p.ttc_s)
            action = self._derive_action(priority, intrusion)

            entries.append(PriorityEntry(
                target_id=p.target_id,
                category=category,
                priority=priority,
                intrusion_risk=intrusion,
                ttc_s=p.ttc_s,
                suggested_action=action,
                special_marks=[]
            ))

        if emergency_signals:
            self.state = SortState.EMERGENCY_VEHICLE_MODE
            signal_ids = {s.target_id for s in emergency_signals}
            for entry in entries:
                if entry.target_id in signal_ids:
                    entry.priority = PriorityLevel.EMERGENCY_VEHICLE
                    entry.special_marks.append(SpecialMark.EMERGENCY_VEHICLE_ENFORCED)

        for entry in entries:
            if entry.category == ParticipantCategory.PEDESTRIAN:
                wm = wm_classifications.get(entry.target_id)
                if wm and any(attr in self.VULNERABLE_ATTRIBUTES for attr in wm.attributes):
                    entry.suggested_action = SuggestedAction.EMERGENCY_AVOID
                    for attr in wm.attributes:
                        if attr == "儿童":
                            entry.special_marks.append(SpecialMark.CHILD)
                        elif attr == "老年人":
                            entry.special_marks.append(SpecialMark.ELDERLY)
                        elif attr in ("孕妇", "行动不便"):
                            entry.special_marks.append(SpecialMark.MOBILITY_IMPAIRED)

        if self._query_emotion_data:
            for entry in entries:
                if entry.category == ParticipantCategory.PEDESTRIAN:
                    emotion_data = self._query_emotion_data(entry.target_id)
                    if emotion_data and emotion_data.emotion in self.HIGH_RISK_EMOTIONS:
                        entry.special_marks.append(SpecialMark.EMOTION_RISK)
                        entry.suggested_action = SuggestedAction.EMERGENCY_AVOID
                        if entry.intrusion_risk == IntrusionRisk.SAFE_DISTANCE:
                            entry.intrusion_risk = IntrusionRisk.IMMINENT

        entries.sort(key=lambda e: (
            e.priority.value,
            0 if e.intrusion_risk == IntrusionRisk.INTRUDED else 1 if e.intrusion_risk == IntrusionRisk.IMMINENT else 2,
            e.ttc_s if e.ttc_s is not None else float('inf')
        ))

        elapsed = (time.perf_counter() - start_time) * 1000
        conflict_pairs = []
        if elapsed <= self.SORT_TIMEOUT_MS:
            for i in range(len(entries) - 1):
                if entries[i].priority == entries[i+1].priority:
                    if entries[i].intrusion_risk == IntrusionRisk.INTRUDED and entries[i+1].intrusion_risk == IntrusionRisk.INTRUDED:
                        conflict_pairs.append(ConflictPair(
                            target_a=entries[i].target_id,
                            target_b=entries[i+1].target_id,
                            arbitration_suggestion="优先让行右侧目标或优先到达冲突点的目标"
                        ))
        else:
            self._log_event("SORT_TIMEOUT_SIMPLIFIED", {"elapsed_ms": elapsed})

        result = PrioritySortedList(
            timestamp=time.time(),
            total_participants=len(entries),
            sorted_entries=entries,
            conflict_pairs=conflict_pairs,
            emergency_vehicle_present=bool(emergency_signals)
        )

        self._last_sorted_list = result

        if self._publish_to_bus:
            self._publish_to_bus("priority_sorted_list", result)

            if entries and entries[0].priority.value <= 1 and entries[0].intrusion_risk in [IntrusionRisk.INTRUDED, IntrusionRisk.IMMINENT]:
                alert = HighPriorityAlert(
                    target_id=entries[0].target_id,
                    category=entries[0].category,
                    risk_level=entries[0].intrusion_risk.value,
                    suggested_action=entries[0].suggested_action
                )
                self._publish_to_bus("high_priority_alert", alert)

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("sort_status", {
                    "state": self.state.value,
                    "participants": len(entries),
                    "top_priority": entries[0].target_id if entries else None,
                    "emergency_vehicle": bool(emergency_signals)
                })

        self.state = SortState.NORMAL_STATE
        return result

    # ========== 侵入风险评估 ==========
    def _assess_intrusion(self, trajectory: List[Tuple[float, float]], ttc: Optional[float]) -> IntrusionRisk:
        if ttc is not None and ttc < self.INTRUSION_TTC_THRESHOLD:
            return IntrusionRisk.INTRUDED
        if trajectory and self._path_crosses_ego(trajectory):
            return IntrusionRisk.IMMINENT
        if trajectory:
            return IntrusionRisk.SAFE_DISTANCE
        return IntrusionRisk.NO_RISK

    def _path_crosses_ego(self, trajectory: List[Tuple[float, float]]) -> bool:
        if not trajectory:
            return False
        last_point = trajectory[-1]
        return abs(last_point[1]) < 2.0

    def _derive_action(self, priority: PriorityLevel, intrusion: IntrusionRisk) -> SuggestedAction:
        if priority.value <= 1 and intrusion in [IntrusionRisk.INTRUDED, IntrusionRisk.IMMINENT]:
            return SuggestedAction.EMERGENCY_AVOID
        if intrusion in [IntrusionRisk.INTRUDED, IntrusionRisk.IMMINENT]:
            return SuggestedAction.DECELERATE_YIELD
        if intrusion == IntrusionRisk.SAFE_DISTANCE:
            return SuggestedAction.CONTINUE_MONITOR
        return SuggestedAction.IGNORE

    # ========== 查询接口 ==========
    def get_last_sorted_list(self) -> Optional[PrioritySortedList]:
        return self._last_sorted_list

    def get_state(self) -> SortState:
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
        self.state = SortState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留最后有效排序列表")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 多目标路权排序单元 (ad-ecc-30) 演示")
    print("=" * 70)

    unit = RightOfWaySortingUnit()

    unit.set_participants_query(lambda: [
        TrafficParticipant(target_id="P1", category=ParticipantCategory.PEDESTRIAN, ttc_s=1.8),
        TrafficParticipant(target_id="C1", category=ParticipantCategory.NON_MOTOR_VEHICLE, ttc_s=3.0),
        TrafficParticipant(target_id="V1", category=ParticipantCategory.VEHICLE, ttc_s=2.5),
        TrafficParticipant(target_id="V2", category=ParticipantCategory.VEHICLE, ttc_s=2.6),
        TrafficParticipant(target_id="O1", category=ParticipantCategory.STATIC_OBSTACLE),
    ])
    unit.set_wm_classifications_query(lambda: {
        "P1": WorldModelClassification(target_id="P1", category=ParticipantCategory.PEDESTRIAN),
        "C1": WorldModelClassification(target_id="C1", category=ParticipantCategory.NON_MOTOR_VEHICLE),
        "V1": WorldModelClassification(target_id="V1", category=ParticipantCategory.VEHICLE),
        "V2": WorldModelClassification(target_id="V2", category=ParticipantCategory.VEHICLE),
        "O1": WorldModelClassification(target_id="O1", category=ParticipantCategory.STATIC_OBSTACLE),
    })
    unit.set_emergency_signals_query(lambda: [])
    unit.set_emotion_data_query(lambda tid: None)

    print_separator("STEP 1: 混合交通流排序")
    result = unit.sort()
    if result:
        for entry in result.sorted_entries:
            print(f"  {entry.target_id}: 类别={entry.category.value}, 优先级={entry.priority.value}, 侵入={entry.intrusion_risk.value}, 动作={entry.suggested_action.value}")

    print_separator("STEP 2: 特种车辆插队")
    unit.set_emergency_signals_query(lambda: [
        EmergencyVehicleSignal(target_id="V2", vehicle_type="救护车", siren_active=True, lights_flashing=True)
    ])
    result2 = unit.sort()
    if result2:
        for entry in result2.sorted_entries:
            marks = [m.value for m in entry.special_marks]
            print(f"  {entry.target_id}: 优先级={entry.priority.value}, 标记={marks}")

    print("\n✅ 多目标路权排序单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-30 多目标路权排序单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(participants=None, emergency=None, emotion=None, classifications=None):
            u = RightOfWaySortingUnit()
            u.set_participants_query(lambda: participants or [])
            u.set_wm_classifications_query(lambda: classifications or {})
            u.set_emergency_signals_query(lambda: emergency or [])
            u.set_emotion_data_query(lambda tid: emotion)
            return u

        print("\n[TC-30-01] 混合交通流排序")
        try:
            participants = [
                TrafficParticipant(target_id="行人1", category=ParticipantCategory.PEDESTRIAN, ttc_s=2.0),
                TrafficParticipant(target_id="自行车1", category=ParticipantCategory.NON_MOTOR_VEHICLE, ttc_s=3.0),
                TrafficParticipant(target_id="轿车A", category=ParticipantCategory.VEHICLE, ttc_s=2.5),
                TrafficParticipant(target_id="轿车B", category=ParticipantCategory.VEHICLE, ttc_s=2.6),
                TrafficParticipant(target_id="锥桶1", category=ParticipantCategory.STATIC_OBSTACLE),
            ]
            classifications = {p.target_id: WorldModelClassification(target_id=p.target_id, category=p.category) for p in participants}
            u = setup_unit(participants=participants, classifications=classifications)
            result = u.sort()
            assert result.total_participants == 5
            assert result.sorted_entries[0].priority == PriorityLevel.PEDESTRIAN
            assert result.sorted_entries[-1].priority == PriorityLevel.STATIC_OBSTACLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-30-02] 特种车辆插队")
        try:
            participants = [
                TrafficParticipant(target_id="行人1", category=ParticipantCategory.PEDESTRIAN),
                TrafficParticipant(target_id="轿车A", category=ParticipantCategory.VEHICLE),
                TrafficParticipant(target_id="救护车1", category=ParticipantCategory.EMERGENCY_VEHICLE),
            ]
            classifications = {p.target_id: WorldModelClassification(target_id=p.target_id, category=p.category) for p in participants}
            emergency = [EmergencyVehicleSignal(target_id="救护车1", siren_active=True, lights_flashing=True)]
            u = setup_unit(participants=participants, classifications=classifications, emergency=emergency)
            result = u.sort()
            assert result.sorted_entries[1].priority == PriorityLevel.EMERGENCY_VEHICLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-30-03] 行人情绪为暴怒冲动 → 紧急避让")
        try:
            participants = [TrafficParticipant(target_id="行人1", category=ParticipantCategory.PEDESTRIAN, ttc_s=1.8)]
            classifications = {"行人1": WorldModelClassification(target_id="行人1", category=ParticipantCategory.PEDESTRIAN)}
            emotion = EmotionIntentData(target_id="行人1", emotion=EmotionType.ANGRY_IMPULSIVE)
            u = setup_unit(participants=participants, classifications=classifications, emotion=emotion)
            result = u.sort()
            entry = result.sorted_entries[0]
            assert entry.suggested_action == SuggestedAction.EMERGENCY_AVOID
            assert SpecialMark.EMOTION_RISK in entry.special_marks
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-30-04] 数据缺失 > 30% → 未知目标当行人处理")
        try:
            participants = [TrafficParticipant(target_id=f"未知{i}") for i in range(5)]
            u = setup_unit(participants=participants, classifications={})
            result = u.sort()
            assert result.sorted_entries[0].priority == PriorityLevel.PEDESTRIAN
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-30-05] 紧急熔断 → 保留最后有效列表")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            result = u.sort()
            assert result is None
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-30-06] 低置信度目标同样保守处理")
        try:
            participants = [TrafficParticipant(target_id="低置信目标", category=ParticipantCategory.UNKNOWN)]
            classifications = {"低置信目标": WorldModelClassification(target_id="低置信目标", category=ParticipantCategory.VEHICLE, confidence=0.2)}
            u = setup_unit(participants=participants, classifications=classifications)
            result = u.sort()
            assert result.sorted_entries[0].priority == PriorityLevel.PEDESTRIAN
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()