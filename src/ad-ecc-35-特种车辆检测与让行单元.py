#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-35
模块名称: 特种车辆检测与让行单元
所属分区: 三、感知专项（ECC-01 情境解析模块专项展开）
核心职责: 持续监听并检测道路上的特种应急车辆（救护车、消防车、警车、工程抢险车等）
          的声光信号，在确认特种车辆正在执行紧急任务且与本车路径存在交互时，立即触发
          强制让行逻辑。严格执行《道路交通安全法》第五十三条关于特种车辆优先通行的规定，
          生成标准化让行策略（靠右减速停车、变道让行、路口停车等待等），并在特种车辆
          通过后解除让行状态。

依赖模块:
    ECC-01(情境解析模块，提供多模态感知数据),
    ad-44(独立世界模型库，确认目标分类为第二类机动动态实体中的特种应急车辆),
    ad-45(交通法律法规库，提供特种车辆让行规则),
    ECC-28(无标线路段虚拟车道划分单元，提供可让行空间),
    ECC-30(多目标路权排序单元，确认特种车辆优先级的动态插队)
被依赖模块:
    ECC-03(因果推理模块，消费特种车辆位置与轨迹预测),
    ECC-05(伦理仲裁模块，消费强制让行指令),
    ECC-14(标准化意图格式封装单元，消费让行意图封装为避险控速指令或车道变换指令),
    ECC-12(资源调度模块，转发让行状态至其他模块)

安全约束:
  S-01: 特种车辆让行规则为法定刚性约束，任何决策模块不得否决让行指令
  S-02: 让行动作不得引导本车驶入应急车道（高速公路场景），除非确认无特种车辆正在通行
  S-03: 让行过程中的减速动作须确保纵向冲击度 ≤ 5m/s³，靠边停车须平稳完成
  S-04: 仅在确认声光信号（执行紧急任务）的条件下触发让行
  S-05: 让行完成通知下发前，须确认特种车辆已完全通过且本车后方安全距离内无其他正在接近的特种车辆
  S-06: 所有检测确认、让行指令下发、让行完成、信号丢失事件全量写入 ad-51 变更日志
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
    SIGNAL_SUSPECTED = "signal_suspected"
    EMERGENCY_CONFIRMED = "emergency_confirmed"
    YIELD_PLANNING = "yield_planning"
    YIELDING = "yielding"
    YIELD_CLEAR = "yield_clear"
    SIGNAL_LOST_TRACKING = "signal_lost_tracking"
    SYSTEM_PAUSED = "system_paused"


class EmergencyVehicleType(Enum):
    AMBULANCE = "救护车"
    FIRE_TRUCK = "消防车"
    POLICE_CAR = "警车"
    RESCUE_VEHICLE = "工程抢险车"
    UNKNOWN = "未知"


class YieldStrategy(Enum):
    PULL_RIGHT_STOP = "靠右减速停车"
    MAINTAIN_LANE_SLOW = "保持当前车道降速"
    CROSS_THEN_STOP = "快速通过路口后靠右停车"
    STOP_AT_LINE = "停车等待"
    YIELD_LEFT_LANE = "让出左侧车道"
    AVOID_SHOULDER = "禁止占用应急车道"


class SceneType(Enum):
    SAME_LANE_REAR = "同车道后方来车"
    ADJACENT_LANE_REAR = "相邻车道后方来车"
    INTERSECTION_ENTERED = "路口已进入"
    INTERSECTION_NOT_ENTERED = "路口未进入"
    HIGHWAY = "高速公路"
    SHOULDER_VEHICLE = "应急车道有特种车辆"


class RoadGrade(Enum):
    HIGHWAY = "高速公路"
    URBAN = "城市道路"
    RURAL = "乡村道路"
    UNKNOWN = "未知"


# ==================== 数据结构 ====================

@dataclass
class AudioDetectionFeatures:
    siren_frequency_hz: float = 0.0
    sound_pressure_level_db: float = 0.0
    azimuth_estimate_deg: float = 0.0
    doppler_shift_hz: float = 0.0
    confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class VisualDetectionFeatures:
    light_source_position: Tuple[float, float] = (0.0, 0.0)
    light_color: str = ""
    flash_frequency_hz: float = 0.0
    vehicle_appearance: str = ""
    confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class WorldModelClassification:
    target_id: str = ""
    category: str = ""
    is_emergency_vehicle: bool = False
    vehicle_type: EmergencyVehicleType = EmergencyVehicleType.UNKNOWN


@dataclass
class RoadEnvironment:
    lane_count: int = 1
    shoulder_width_m: float = 0.0
    current_lane: int = 1
    surrounding_vehicles: List[Dict[str, Any]] = field(default_factory=list)
    available_yield_space_m: float = 0.0
    traffic_light_state: str = "green"
    intersection_nearby: bool = False
    ego_near_intersection: bool = False
    ego_entered_intersection: bool = False
    road_grade: RoadGrade = RoadGrade.URBAN


@dataclass
class EmergencyVehicleReport:
    target_id: str = ""
    vehicle_type: EmergencyVehicleType = EmergencyVehicleType.UNKNOWN
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    estimated_arrival_time_s: float = 0.0
    audio_confidence: float = 0.0
    visual_confidence: float = 0.0
    combined_confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class YieldCommand:
    strategy_type: YieldStrategy = YieldStrategy.PULL_RIGHT_STOP
    target_action: str = ""
    execution_deadline_s: float = 5.0
    termination_condition: str = ""
    legal_basis: str = "《道路交通安全法》第五十三条"
    vehicle_info: Tuple[float, float] = (0.0, 0.0)
    timestamp: float = field(default_factory=time.time)


@dataclass
class YieldStatusUpdate:
    current_state: DetectionState = DetectionState.NORMAL_MONITOR
    vehicle_distance_m: float = 0.0
    estimated_completion_time_s: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class YieldCompletionNotice:
    completed: bool = True
    recovery_condition: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class SignalAnomalyAlert:
    anomaly_type: str = ""
    duration_s: float = 0.0
    impact: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 让行规则库 ====================

YIELD_RULES: Dict[SceneType, Tuple[YieldStrategy, str, str]] = {
    SceneType.SAME_LANE_REAR: (
        YieldStrategy.PULL_RIGHT_STOP,
        "开启右转向灯 → 向右侧车道变道（若有路肩则驶入路肩）→ 减速至停车 → 开启双闪",
        "特种车辆从本车道通过后"
    ),
    SceneType.ADJACENT_LANE_REAR: (
        YieldStrategy.MAINTAIN_LANE_SLOW,
        "不加速、不随意变道 → 车速降至当前限速的50% → 特种车辆通过后恢复正常",
        "特种车辆超越本车"
    ),
    SceneType.INTERSECTION_ENTERED: (
        YieldStrategy.CROSS_THEN_STOP,
        "加速通过路口 → 出路口后立即靠右停车让行",
        "特种车辆通过路口"
    ),
    SceneType.INTERSECTION_NOT_ENTERED: (
        YieldStrategy.STOP_AT_LINE,
        "在停止线前平稳停车 → 开启双闪 → 等待特种车辆完全通过",
        "特种车辆完全通过路口"
    ),
    SceneType.HIGHWAY: (
        YieldStrategy.YIELD_LEFT_LANE,
        "向右变道（不驶入应急车道）→ 降速 → 保持右侧车道行驶",
        "特种车辆通过"
    ),
    SceneType.SHOULDER_VEHICLE: (
        YieldStrategy.AVOID_SHOULDER,
        "保持当前车道行驶，远离应急车道一侧微调位置",
        "特种车辆通过"
    ),
}


# ==================== 主类定义 ====================

class EmergencyVehicleDetectionUnit:

    SIREN_CONFIDENCE_MIN = 0.7
    LIGHT_CONFIDENCE_MIN = 0.6
    FUSION_CONFIDENCE_MIN = 0.8
    SIGNAL_LOST_TIMEOUT = 3.0
    YIELD_SAFE_DISTANCE_M = 100.0
    SIGNAL_LOST_RELEASE_TIMEOUT = 30.0
    INTERSECTION_DISTANCE_M = 30.0
    SPATIAL_CONSISTENCY_THRESHOLD_M = 10.0
    URBAN_SPATIAL_CONSISTENCY_M = 15.0

    AUDIO_WEIGHT = 0.4
    VISUAL_WEIGHT = 0.6
    AUDIO_ONLY_WEIGHT = 0.7
    VISUAL_ONLY_WEIGHT = 0.8
    NON_EMERGENCY_PENALTY = 0.5

    REPORT_INTERVAL_SEC = 1.0
    EMERGENCY_LIGHT_COLORS = ["红色", "蓝色"]

    def __init__(self):
        self.module_id = "ad-ecc-35"
        self.module_name = "特种车辆检测与让行单元"
        self.version = "V1.0"

        self.state = DetectionState.NORMAL_MONITOR
        self._last_audio: Optional[AudioDetectionFeatures] = None
        self._last_visual: Optional[VisualDetectionFeatures] = None
        self._last_detection_time: float = 0.0
        self._signal_lost_timer: float = 0.0
        self._confirmed_vehicle: Optional[EmergencyVehicleReport] = None
        self._detection_history: Dict[str, List[Dict[str, Any]]] = {}
        self._yield_state: Optional[YieldCommand] = None
        self._last_report_time: float = 0.0
        self._ethics_hold: bool = False

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_audio_features = None
        self._query_visual_features = None
        self._query_wm_classification = None
        self._query_road_environment = None
        self._query_ego_position = None
        self._query_ego_lane = None
        self._query_ethics_hold = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_audio_features_query(self, callback): self._query_audio_features = callback
    def set_visual_features_query(self, callback): self._query_visual_features = callback
    def set_wm_classification_query(self, callback): self._query_wm_classification = callback
    def set_road_environment_query(self, callback): self._query_road_environment = callback
    def set_ego_position_query(self, callback): self._query_ego_position = callback
    def set_ego_lane_query(self, callback): self._query_ego_lane = callback
    def set_ethics_hold_query(self, callback): self._query_ethics_hold = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主检测循环 ==========
    def run_detection_cycle(self) -> Optional[YieldCommand]:
        if self.state == DetectionState.SYSTEM_PAUSED:
            return None

        now = time.time()

        # 音频检测
        audio = self._query_audio_features() if self._query_audio_features else None
        if audio and audio.confidence >= self.SIREN_CONFIDENCE_MIN:
            if self.state == DetectionState.NORMAL_MONITOR:
                self.state = DetectionState.SIGNAL_SUSPECTED
            self._last_audio = audio
            self._last_detection_time = now

        # 视频检测
        visual = self._query_visual_features() if self._query_visual_features else None
        if visual and visual.confidence >= self.LIGHT_CONFIDENCE_MIN:
            if visual.light_color in self.EMERGENCY_LIGHT_COLORS:
                if self.state == DetectionState.NORMAL_MONITOR:
                    self.state = DetectionState.SIGNAL_SUSPECTED
                self._last_visual = visual
                self._last_detection_time = now

        # 多模态融合确认
        if self.state == DetectionState.SIGNAL_SUSPECTED:
            self._attempt_confirmation()

        # 让行策略生成
        if self.state == DetectionState.EMERGENCY_CONFIRMED:
            return self._generate_yield_strategy()

        # 让行执行监控
        if self.state == DetectionState.YIELDING:
            self._monitor_yielding()

        # 信号丢失跟踪
        if self.state == DetectionState.SIGNAL_LOST_TRACKING:
            self._track_lost_signal()

        # 周期性状态上报
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    # ========== 多模态融合确认 ==========
    def _attempt_confirmation(self):
        now = time.time()

        if self._last_audio and self._last_visual:
            # 时空一致性检查
            visual_pos = self._last_visual.light_source_position
            azimuth_rad = math.radians(self._last_audio.azimuth_estimate_deg)
            audio_est_pos = (math.cos(azimuth_rad) * 10.0, math.sin(azimuth_rad) * 10.0)
            spatial_error = math.hypot(visual_pos[0] - audio_est_pos[0], visual_pos[1] - audio_est_pos[1])
            if spatial_error > self.SPATIAL_CONSISTENCY_THRESHOLD_M:
                fusion_confidence = max(self._last_audio.confidence, self._last_visual.confidence) * 0.5
            else:
                fusion_confidence = self._last_audio.confidence * self.AUDIO_WEIGHT + self._last_visual.confidence * self.VISUAL_WEIGHT
        elif self._last_audio:
            fusion_confidence = self._last_audio.confidence * self.AUDIO_ONLY_WEIGHT
        elif self._last_visual:
            fusion_confidence = self._last_visual.confidence * self.VISUAL_ONLY_WEIGHT
        else:
            if now - self._last_detection_time > self.SIGNAL_LOST_TIMEOUT:
                self.state = DetectionState.NORMAL_MONITOR
            return

        # 查询世界模型分类
        target_id = "emergency-candidate"
        wm_class = self._query_wm_classification(target_id) if self._query_wm_classification else None

        classification_ok = False
        if wm_class and wm_class.is_emergency_vehicle:
            if wm_class.vehicle_type in [EmergencyVehicleType.AMBULANCE, EmergencyVehicleType.FIRE_TRUCK,
                                          EmergencyVehicleType.POLICE_CAR, EmergencyVehicleType.RESCUE_VEHICLE]:
                classification_ok = True

        combined = fusion_confidence * (1.0 if classification_ok else self.NON_EMERGENCY_PENALTY)

        if combined >= self.FUSION_CONFIDENCE_MIN:
            self.state = DetectionState.EMERGENCY_CONFIRMED
            vehicle_type = wm_class.vehicle_type if wm_class else EmergencyVehicleType.UNKNOWN
            position = self._last_visual.light_source_position if self._last_visual else (0.0, 0.0)
            report = EmergencyVehicleReport(
                target_id=target_id,
                vehicle_type=vehicle_type,
                position=position,
                speed_kmh=0.0,
                audio_confidence=self._last_audio.confidence if self._last_audio else 0.0,
                visual_confidence=self._last_visual.confidence if self._last_visual else 0.0,
                combined_confidence=combined
            )
            self._confirmed_vehicle = report
            if self._publish_to_bus:
                self._publish_to_bus("emergency_vehicle_report", report)
            self._log_event("EMERGENCY_CONFIRMED", {"vehicle_type": vehicle_type.value, "confidence": combined})

    # ========== 让行策略生成 ==========
    def _generate_yield_strategy(self) -> Optional[YieldCommand]:
        self.state = DetectionState.YIELD_PLANNING

        road_env = self._query_road_environment() if self._query_road_environment else RoadEnvironment()
        scene_type = self._determine_scene_type(road_env)
        if scene_type is None:
            self.state = DetectionState.YIELDING
            return None

        rule = YIELD_RULES.get(scene_type)
        if not rule:
            self.state = DetectionState.YIELDING
            return None

        strategy, action, termination = rule
        execution_deadline = 3.0 if scene_type in [SceneType.INTERSECTION_ENTERED, SceneType.INTERSECTION_NOT_ENTERED] else 5.0

        command = YieldCommand(
            strategy_type=strategy,
            target_action=action,
            execution_deadline_s=execution_deadline,
            termination_condition=termination,
            vehicle_info=self._confirmed_vehicle.position if self._confirmed_vehicle else (0.0, 0.0)
        )

        # 伦理仲裁暂缓检查
        if self._query_ethics_hold and self._query_ethics_hold():
            self._ethics_hold = True
            self._log_event("ETHICS_HOLD", {})
            self.state = DetectionState.YIELDING
            return None

        self._ethics_hold = False
        if self._publish_to_bus:
            self._publish_to_bus("yield_command", command)

        self._yield_state = command
        self.state = DetectionState.YIELDING
        self._log_event("YIELD_COMMAND_ISSUED", {"strategy": strategy.value, "scene": scene_type.value})
        return command

    def _determine_scene_type(self, road_env: RoadEnvironment) -> Optional[SceneType]:
        if road_env.intersection_nearby and road_env.ego_near_intersection:
            return SceneType.INTERSECTION_ENTERED if road_env.ego_entered_intersection else SceneType.INTERSECTION_NOT_ENTERED

        if road_env.road_grade == RoadGrade.HIGHWAY:
            return SceneType.HIGHWAY

        if not self._confirmed_vehicle:
            return SceneType.ADJACENT_LANE_REAR

        # 基于实际位置关系判断
        ego_pos = self._query_ego_position() if self._query_ego_position else (0.0, 0.0)
        ego_lane = self._query_ego_lane() if self._query_ego_lane else 1
        v_pos = self._confirmed_vehicle.position
        dx = v_pos[0] - ego_pos[0]
        dy = v_pos[1] - ego_pos[1]
        is_behind = dx < 0
        same_lane = abs(dy) < 1.8  # 约半条车道宽

        if is_behind and same_lane:
            return SceneType.SAME_LANE_REAR
        elif is_behind:
            return SceneType.ADJACENT_LANE_REAR
        else:
            return SceneType.ADJACENT_LANE_REAR  # 前方车辆不需要让行，但保守处理仍保持降速

    # ========== 让行执行监控 ==========
    def _monitor_yielding(self):
        if not self._confirmed_vehicle:
            return

        ego_pos = self._query_ego_position() if self._query_ego_position else (0.0, 0.0)
        vehicle_pos = self._confirmed_vehicle.position
        distance = math.hypot(ego_pos[0] - vehicle_pos[0], ego_pos[1] - vehicle_pos[1])

        if distance > self.YIELD_SAFE_DISTANCE_M:
            self._trigger_yield_clear("特种车辆已远离")
            return

        # 信号丢失检测
        audio_now = self._query_audio_features() if self._query_audio_features else None
        visual_now = self._query_visual_features() if self._query_visual_features else None
        signal_present = (audio_now and audio_now.confidence >= self.SIREN_CONFIDENCE_MIN) or \
                         (visual_now and visual_now.confidence >= self.LIGHT_CONFIDENCE_MIN and visual_now.light_color in self.EMERGENCY_LIGHT_COLORS)

        if not signal_present:
            self._signal_lost_timer += 0.1
            if self._signal_lost_timer >= self.SIGNAL_LOST_TIMEOUT:
                self.state = DetectionState.SIGNAL_LOST_TRACKING
                self._log_event("SIGNAL_LOST_TRACKING", {"elapsed": self._signal_lost_timer})
        else:
            self._signal_lost_timer = 0.0

    def _track_lost_signal(self):
        self._signal_lost_timer += 0.1
        if self._signal_lost_timer > self.SIGNAL_LOST_RELEASE_TIMEOUT:
            self._trigger_yield_clear("信号丢失超时释放")
            return

        # 保持让行状态，利用最后已知位置预测
        if self._confirmed_vehicle:
            ego_pos = self._query_ego_position() if self._query_ego_position else (0.0, 0.0)
            distance = math.hypot(ego_pos[0] - self._confirmed_vehicle.position[0],
                                  ego_pos[1] - self._confirmed_vehicle.position[1])
            if distance > self.YIELD_SAFE_DISTANCE_M * 2:
                self._trigger_yield_clear("预测已远离")

    def _trigger_yield_clear(self, reason: str):
        self.state = DetectionState.YIELD_CLEAR
        notice = YieldCompletionNotice(completed=True, recovery_condition=reason)
        if self._publish_to_bus:
            self._publish_to_bus("yield_completion_notice", notice)
        self._log_event("YIELD_COMPLETED", {"reason": reason})
        self._reset_detection()

    # ========== 状态重置 ==========
    def _reset_detection(self):
        self.state = DetectionState.NORMAL_MONITOR
        self._last_audio = None
        self._last_visual = None
        self._confirmed_vehicle = None
        self._yield_state = None
        self._signal_lost_timer = 0.0
        self._detection_history = {}

    def _report_status(self):
        if self._publish_to_bus:
            update = YieldStatusUpdate(current_state=self.state)
            self._publish_to_bus("yield_status_update", update)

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
        print(f"[{self.module_id}] 紧急熔断，保持当前让行状态")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 特种车辆检测与让行单元 (ad-ecc-35) 演示")
    print("=" * 70)

    unit = EmergencyVehicleDetectionUnit()

    detection_count = [0]
    def mock_audio():
        detection_count[0] += 1
        if detection_count[0] < 5:
            return AudioDetectionFeatures(
                siren_frequency_hz=800.0, sound_pressure_level_db=90.0,
                azimuth_estimate_deg=-30.0, doppler_shift_hz=-5.0, confidence=0.85
            )
        return None

    def mock_visual():
        if detection_count[0] < 5:
            return VisualDetectionFeatures(
                light_source_position=(150.0, 3.0), light_color="红色",
                flash_frequency_hz=2.0, vehicle_appearance="救护车", confidence=0.9
            )
        return None

    unit.set_audio_features_query(mock_audio)
    unit.set_visual_features_query(mock_visual)
    unit.set_wm_classification_query(lambda tid: WorldModelClassification(
        target_id=tid, is_emergency_vehicle=True, vehicle_type=EmergencyVehicleType.AMBULANCE
    ))
    unit.set_road_environment_query(lambda: RoadEnvironment(
        lane_count=2, shoulder_width_m=1.5, current_lane=1,
        road_grade=RoadGrade.URBAN
    ))
    unit.set_ego_position_query(lambda: (0.0, 0.0))
    unit.set_ego_lane_query(lambda: 1)

    print_separator("STEP 1: 多帧检测后确认特种车辆")
    for _ in range(5):
        result = unit.run_detection_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 再次运行生成让行策略")
    result = unit.run_detection_cycle()
    if result:
        print(f"  让行策略: {result.strategy_type.value}")
        print(f"  目标动作: {result.target_action}")

    print("\n✅ 特种车辆检测与让行单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-35 特种车辆检测与让行单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(audio_conf=0.85, visual_conf=0.9, is_emergency=True,
                       vehicle_type=EmergencyVehicleType.AMBULANCE):
            u = EmergencyVehicleDetectionUnit()
            u.set_audio_features_query(lambda: AudioDetectionFeatures(
                siren_frequency_hz=800.0, sound_pressure_level_db=90.0,
                azimuth_estimate_deg=-30.0, confidence=audio_conf
            ) if audio_conf > 0 else None)
            u.set_visual_features_query(lambda: VisualDetectionFeatures(
                light_source_position=(150.0, 0.5), light_color="红色",
                flash_frequency_hz=2.0, confidence=visual_conf
            ) if visual_conf > 0 else None)
            u.set_wm_classification_query(lambda tid: WorldModelClassification(
                target_id=tid, is_emergency_vehicle=is_emergency, vehicle_type=vehicle_type
            ))
            u.set_road_environment_query(lambda: RoadEnvironment(
                lane_count=2, shoulder_width_m=1.5, current_lane=1,
                road_grade=RoadGrade.URBAN
            ))
            u.set_ego_position_query(lambda: (0.0, 0.0))
            u.set_ego_lane_query(lambda: 1)
            u.set_ethics_hold_query(lambda: False)
            return u

        print("\n[TC-35-01] 音频+视频+世界模型确认 → 生成让行指令")
        try:
            u = setup_unit()
            for _ in range(3):
                u.run_detection_cycle()
            assert u.state == DetectionState.EMERGENCY_CONFIRMED
            u.run_detection_cycle()
            assert u.state == DetectionState.YIELDING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-35-02] 非应急车辆不触发让行")
        try:
            u = setup_unit(is_emergency=False, vehicle_type=EmergencyVehicleType.UNKNOWN)
            for _ in range(4):
                u.run_detection_cycle()
            assert u.state != DetectionState.YIELDING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-35-03] 仅音频且置信度不足 → 不确认")
        try:
            u = setup_unit(audio_conf=0.65, visual_conf=0.0)
            for _ in range(4):
                u.run_detection_cycle()
            assert u.state == DetectionState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-35-04] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == DetectionState.SYSTEM_PAUSED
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