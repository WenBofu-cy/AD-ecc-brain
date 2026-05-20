#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-47
模块名称: 乘客舒适度评估与调节单元
所属分区: 七、人机交互与乘客体验
核心职责: 实时评估车辆行驶过程中的多维舒适性指标（纵向冲击度、横向冲击度、垂向振动、
          噪声水平、车内温度、晕车风险），根据用户设定的驾驶风格偏好（平顺舒适/标准通勤/
          高效通行）及当前乘客状态，动态生成舒适度约束参数下发至运动小脑。在保证安全的
          前提下，最大限度优化乘客的乘坐体验，实现真正的“千人千面”舒适性调节。

依赖模块:
    ECC-15(驾驶风格适配单元，提供用户设定的风格偏好),
    ECC-01(情境解析模块，提供路面质量与天气信息),
    ECC-17(车辆基础状态感知单元，提供车速、加速度、悬架状态、车内温度、座椅占位),
    ad-44(独立世界模型库，提供路面类型与摩擦系数),
    MCC(运动小脑，通过CerebellumBus接收本模块输出的舒适度约束参数)
被依赖模块:
    ECC-14(标准化意图格式封装单元，可参考舒适度约束进行意图微调),
    ECC-12(资源调度模块，接收舒适度状态上报)

安全约束:
  S-01: 舒适度调节永远不得突破安全边界。任何舒适度约束参数必须在车辆动力学极限与交通法规范围内
  S-02: 晕车防护触发的平顺模式与限速建议，若与当前安全需求（如紧急避险）冲突，安全需求优先
  S-03: 恶劣路面（非铺装/严重颠簸）建议的车速上限为硬性约束，不可被驾驶风格偏好覆盖
  S-04: 晕车高风险时强制切换至最平顺模式，但保留驾驶员主动超控的权限（若有人工驾驶）
  S-05: 舒适度调节对运动小脑的输出仅作为“约束”而非“指令”，MCC在安全前提下尽力满足，不强制执行
  S-06: 所有晕车防护触发、舒适度劣化、路面适应事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
from collections import deque
import time
import uuid
import math


# ==================== 枚举定义 ====================

class ComfortState(Enum):
    """舒适度评估单元内部状态"""
    NORMAL_EVALUATION = "normal_evaluation"
    COMFORT_DEGRADING = "comfort_degrading"
    MOTION_SICKNESS_PROTECT = "motion_sickness_protect"
    ROUGH_ROAD_ADAPT = "rough_road_adapt"
    PARKED_COMFORT = "parked_comfort"
    SYSTEM_PAUSED = "system_paused"


class DrivingStyle(Enum):
    """驾驶风格偏好"""
    COMFORT = "平顺舒适"
    STANDARD = "标准通勤"
    EFFICIENT = "高效通行"


class SuspensionMode(Enum):
    """悬架模式"""
    COMFORT = "舒适"
    NORMAL = "标准"
    SPORT = "运动"
    OFFROAD = "越野"


class RoadQuality(Enum):
    """路面质量"""
    EXCELLENT = "优秀"
    GOOD = "良好"
    FAIR = "一般"
    POOR = "差"
    VERY_POOR = "极差"


# ==================== 数据结构 ====================

@dataclass
class VehicleDynamics:
    """车辆动态数据"""
    longitudinal_accel_ms2: float = 0.0
    lateral_accel_ms2: float = 0.0
    vertical_accel_ms2: float = 0.0
    yaw_rate_rads: float = 0.0
    speed_kmh: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class DrivingStylePreference:
    """驾驶风格偏好"""
    style: DrivingStyle = DrivingStyle.STANDARD
    follow_time_gap_s: float = 2.0
    lane_change_strategy: str = "适中"
    accel_decel_characteristic: str = "标准"


@dataclass
class RoadQualityInfo:
    """路面质量信息"""
    road_type: str = "沥青"
    smoothness_score: RoadQuality = RoadQuality.GOOD
    pothole_speedbump_detected: bool = False
    bump_index: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class CabinEnvironment:
    """车内环境数据"""
    cabin_temp_c: float = 22.0
    seat_occupancy: Dict[int, bool] = field(default_factory=lambda: {0: True})
    seatbelt_fastened: Dict[int, bool] = field(default_factory=dict)
    window_status: str = "closed"
    ac_status: str = "auto"
    timestamp: float = field(default_factory=time.time)


@dataclass
class MotionSicknessRisk:
    """乘客晕车风险评估"""
    sickness_probability: float = 0.0
    contributing_factors: Dict[str, float] = field(default_factory=dict)
    primary_factor: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class SuspensionStatus:
    """悬架系统状态"""
    current_damping_mode: SuspensionMode = SuspensionMode.NORMAL
    air_suspension_height: str = "标准"
    fault_code: str = ""


@dataclass
class ComfortConstraints:
    """舒适度约束参数（下发给MCC运动小脑）"""
    max_longitudinal_jerk_ms3: float = 3.0
    max_lateral_jerk_ms3: float = 2.5
    target_vertical_vibration_rms: float = 0.5
    suggested_suspension_mode: SuspensionMode = SuspensionMode.NORMAL
    suggested_speed_limit_kmh: float = 120.0
    global_smooth_factor: float = 1.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class MotionSicknessProtectionCommand:
    """晕车防护指令"""
    force_comfort_mode: bool = True
    suggest_pull_over_rest: bool = False
    enhance_ventilation: bool = True
    timestamp: float = field(default_factory=time.time)


@dataclass
class CabinComfortCommand:
    """车内舒适度调节指令"""
    target_temp_c: float = 22.0
    fan_speed: str = "auto"
    seat_heating: Dict[int, bool] = field(default_factory=dict)
    seat_ventilation: Dict[int, bool] = field(default_factory=dict)
    fragrance: str = "off"
    ambient_light: str = "auto"
    timestamp: float = field(default_factory=time.time)


@dataclass
class ComfortEvaluationReport:
    """舒适度评估报告"""
    current_comfort_score: float = 0.0
    dimension_scores: Dict[str, float] = field(default_factory=dict)
    exceeded_thresholds: List[str] = field(default_factory=list)
    active_protections: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)


@dataclass
class RoughRoadSpeedLimitSuggestion:
    """颠簸路段限速建议"""
    suggested_speed_limit_kmh: float = 20.0
    reason: str = "路面颠簸"
    estimated_duration_s: float = 0.0
    timestamp: float = field(default_factory=time.time)


# ==================== 舒适度阈值表 ====================

COMFORT_THRESHOLDS: Dict[DrivingStyle, Dict[str, float]] = {
    DrivingStyle.COMFORT: {
        "max_longitudinal_jerk_ms3": 2.5,
        "max_lateral_jerk_ms3": 1.5,
        "max_vertical_vibration_rms": 0.3,
        "max_yaw_rate_change": 0.5,
        "max_noise_dba": 65.0,
        "max_temp_deviation_c": 1.0,
        "max_motion_sickness_index": 0.2,
    },
    DrivingStyle.STANDARD: {
        "max_longitudinal_jerk_ms3": 3.5,
        "max_lateral_jerk_ms3": 2.5,
        "max_vertical_vibration_rms": 0.5,
        "max_yaw_rate_change": 0.8,
        "max_noise_dba": 70.0,
        "max_temp_deviation_c": 1.5,
        "max_motion_sickness_index": 0.4,
    },
    DrivingStyle.EFFICIENT: {
        "max_longitudinal_jerk_ms3": 5.0,
        "max_lateral_jerk_ms3": 3.0,
        "max_vertical_vibration_rms": 0.8,
        "max_yaw_rate_change": 1.2,
        "max_noise_dba": 75.0,
        "max_temp_deviation_c": 2.0,
        "max_motion_sickness_index": 0.6,
    },
}


# ==================== 主类定义 ====================

class PassengerComfortUnit:
    """
    乘客舒适度评估与调节单元
    
    职责:
    1. 实时评估多维舒适性指标
    2. 根据驾驶风格偏好动态生成舒适度约束参数
    3. 晕车风险评估与防护
    4. 恶劣路面适应与驻车舒适管理
    5. 所有舒适度约束通过CerebellumBus下发至MCC运动小脑
    """

    # 晕车风险评估参数
    MOTION_SICKNESS_HISTORY_WINDOW_S = 120.0
    MOTION_SICKNESS_SMOOTHING_FACTOR = 0.2
    HIGH_SICKNESS_THRESHOLD = 0.7
    CRITICAL_SICKNESS_THRESHOLD = 0.9
    SICKNESS_RECOVERY_THRESHOLD = 0.3

    # 纵向冲击度阈值（用于晕车评估）
    LONGITUDINAL_JERK_SICKNESS_THRESHOLD = 3.0
    LATERAL_JERK_SICKNESS_THRESHOLD = 2.0

    # 低频晃动频段（Hz）
    LOW_FREQ_SWAY_MIN_HZ = 0.1
    LOW_FREQ_SWAY_MAX_HZ = 0.5

    # 晕车贡献权重
    SWAY_WEIGHT = 0.40
    ACCEL_WEIGHT = 0.30
    LATERAL_WEIGHT = 0.20
    TEMP_WEIGHT = 0.10

    # 温度不适阈值
    TEMP_HIGH_UNCOMFORTABLE_C = 28.0
    TEMP_LOW_UNCOMFORTABLE_C = 15.0

    # 恶劣路面判定
    ROUGH_ROAD_BUMP_INDEX_THRESHOLD = 0.7
    ROUGH_ROAD_SPEED_LIMIT_UNPAVED_KMH = 20.0
    ROUGH_ROAD_SPEED_LIMIT_PAVED_KMH = 30.0

    # 舒适度修正上限
    MAX_CORRECTION_TIGHTENING = 0.5
    GLOBAL_SMOOTH_FACTOR = 0.8

    # 状态上报间隔（秒）
    REPORT_INTERVAL_SEC = 5.0

    # 历史数据缓冲区大小
    HISTORY_BUFFER_SIZE = 120 * 100  # 120秒 × 100Hz

    def __init__(self):
        self.module_id = "ad-ecc-47"
        self.module_name = "乘客舒适度评估与调节单元"
        self.version = "V1.0"

        self.state = ComfortState.NORMAL_EVALUATION
        self._current_style = DrivingStyle.STANDARD
        self._style_preference = DrivingStylePreference()

        # 历史数据缓冲区（用于晕车评估）
        self._longitudinal_jerk_history: deque = deque(maxlen=self.HISTORY_BUFFER_SIZE)
        self._lateral_jerk_history: deque = deque(maxlen=self.HISTORY_BUFFER_SIZE)
        self._vertical_vibration_history: deque = deque(maxlen=self.HISTORY_BUFFER_SIZE)

        # 晕车指数平滑值
        self._sickness_index_smoothed: float = 0.0

        # 最后有效约束参数
        self._last_constraints: Optional[ComfortConstraints] = None

        # 状态上报
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_vehicle_dynamics = None         # Callable[[], Optional[VehicleDynamics]]
        self._query_driving_style = None            # Callable[[], DrivingStylePreference]
        self._query_road_quality = None             # Callable[[], Optional[RoadQualityInfo]]
        self._query_cabin_environment = None        # Callable[[], Optional[CabinEnvironment]]
        self._query_suspension_status = None        # Callable[[], Optional[SuspensionStatus]]
        self._publish_to_mcc = None                 # Callable[[str, Any], None]  CerebellumBus
        self._publish_to_bus = None                 # Callable[[str, Any], None]  MemoryBus
        self._publish_to_body = None                # Callable[[str, Any], None]  车身总线

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_vehicle_dynamics_query(self, callback):
        self._query_vehicle_dynamics = callback

    def set_driving_style_query(self, callback):
        self._query_driving_style = callback

    def set_road_quality_query(self, callback):
        self._query_road_quality = callback

    def set_cabin_environment_query(self, callback):
        self._query_cabin_environment = callback

    def set_suspension_status_query(self, callback):
        self._query_suspension_status = callback

    def set_mcc_publisher(self, callback):
        """设置CerebellumBus发布回调（向MCC下发舒适度约束）"""
        self._publish_to_mcc = callback

    def set_bus_publisher(self, callback):
        """设置MemoryBus发布回调"""
        self._publish_to_bus = callback

    def set_body_bus_publisher(self, callback):
        """设置车身总线发布回调（向空调/座椅等发送指令）"""
        self._publish_to_body = callback

    # ========== 主评估循环 ==========
    def run_evaluation_cycle(self):
        """执行一次舒适度评估周期"""
        if self.state == ComfortState.SYSTEM_PAUSED:
            return

        now = time.time()

        # 更新驾驶风格
        style_pref = self._query_driving_style() if self._query_driving_style else None
        if style_pref and style_pref.style != self._current_style:
            self._current_style = style_pref.style
            self._style_preference = style_pref
            self._log_event("STYLE_UPDATED", {"style": style_pref.style.value})
            # 向MCC发送新风格的基础约束参数
            self._send_base_comfort_constraints()

        # 获取车辆动态数据
        dynamics = self._query_vehicle_dynamics() if self._query_vehicle_dynamics else None
        road = self._query_road_quality() if self._query_road_quality else None
        cabin = self._query_cabin_environment() if self._query_cabin_environment else None

        # 驻车状态判定
        if cabin and self._is_parked(cabin, dynamics):
            if self.state != ComfortState.PARKED_COMFORT:
                self.state = ComfortState.PARKED_COMFORT
                self._manage_parked_comfort(cabin)
            return
        elif self.state == ComfortState.PARKED_COMFORT:
            self.state = ComfortState.NORMAL_EVALUATION

        # 恶劣路面适应判定
        if road and self._is_rough_road(road):
            if self.state != ComfortState.ROUGH_ROAD_ADAPT:
                self.state = ComfortState.ROUGH_ROAD_ADAPT
                self._apply_rough_road_adaptation(road)
            return
        elif self.state == ComfortState.ROUGH_ROAD_ADAPT:
            self.state = ComfortState.NORMAL_EVALUATION
            self._send_comfort_recovery()

        # 更新历史数据
        if dynamics:
            self._update_history(dynamics)

        # 晕车风险评估
        sickness_index, primary_factor = self._assess_motion_sickness(cabin)
        self._sickness_index_smoothed = (
            self._sickness_index_smoothed * (1 - self.MOTION_SICKNESS_SMOOTHING_FACTOR) +
            sickness_index * self.MOTION_SICKNESS_SMOOTHING_FACTOR
        )

        # 晕车风险防护
        if self._sickness_index_smoothed > self.HIGH_SICKNESS_THRESHOLD:
            if self.state != ComfortState.MOTION_SICKNESS_PROTECT:
                self.state = ComfortState.MOTION_SICKNESS_PROTECT
                self._apply_motion_sickness_protection()
            return
        elif self.state == ComfortState.MOTION_SICKNESS_PROTECT:
            if self._sickness_index_smoothed < self.SICKNESS_RECOVERY_THRESHOLD:
                self.state = ComfortState.NORMAL_EVALUATION
                self._send_comfort_recovery()

        # 常规舒适度指标评估
        if dynamics:
            self._evaluate_comfort_metrics(dynamics, cabin)

        # 周期性状态上报
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_comfort_status()

    # ========== 驻车舒适管理 ==========
    def _is_parked(self, cabin: CabinEnvironment, dynamics: Optional[VehicleDynamics]) -> bool:
        """判定车辆是否处于驻车状态"""
        if dynamics and dynamics.speed_kmh == 0.0:
            return True
        return False

    def _manage_parked_comfort(self, cabin: CabinEnvironment):
        """管理驻车时的车内舒适度"""
        # 温度调节
        target_temp = 22.0
        if cabin.cabin_temp_c > 26.0:
            command = CabinComfortCommand(
                target_temp_c=target_temp,
                fan_speed="中",
                ambient_light="柔和"
            )
            self._publish_to_body("cabin_comfort_command", command)

    # ========== 恶劣路面适应 ==========
    def _is_rough_road(self, road: RoadQualityInfo) -> bool:
        """判定是否为恶劣路面"""
        return road.smoothness_score in [RoadQuality.POOR, RoadQuality.VERY_POOR] or road.bump_index > self.ROUGH_ROAD_BUMP_INDEX_THRESHOLD

    def _apply_rough_road_adaptation(self, road: RoadQualityInfo):
        """应用恶劣路面适应策略"""
        suspension = SuspensionMode.OFFROAD if "非铺装" in road.road_type else SuspensionMode.COMFORT
        speed_limit = self.ROUGH_ROAD_SPEED_LIMIT_UNPAVED_KMH if "非铺装" in road.road_type else self.ROUGH_ROAD_SPEED_LIMIT_PAVED_KMH

        constraints = ComfortConstraints(
            max_longitudinal_jerk_ms3=2.0,
            max_lateral_jerk_ms3=1.5,
            suggested_suspension_mode=suspension,
            suggested_speed_limit_kmh=speed_limit,
            global_smooth_factor=self.GLOBAL_SMOOTH_FACTOR
        )

        self._publish_to_mcc("comfort_constraints", constraints)
        self._last_constraints = constraints

        # 向ECC-14发送颠簸路段限速建议
        speed_suggestion = RoughRoadSpeedLimitSuggestion(
            suggested_speed_limit_kmh=speed_limit,
            reason="路面颠簸",
            estimated_duration_s=30.0
        )
        self._publish_to_bus("rough_road_speed_limit", speed_suggestion)

        self._log_event("ROUGH_ROAD_ADAPT", {
            "road_type": road.road_type,
            "speed_limit": speed_limit
        })

    # ========== 晕车风险评估 ==========
    def _update_history(self, dynamics: VehicleDynamics):
        """更新历史数据缓冲区"""
        self._longitudinal_jerk_history.append(dynamics.longitudinal_accel_ms2)
        self._lateral_jerk_history.append(dynamics.lateral_accel_ms2)
        self._vertical_vibration_history.append(dynamics.vertical_accel_ms2)

    def _assess_motion_sickness(self, cabin: Optional[CabinEnvironment]) -> Tuple[float, str]:
        """
        评估晕车风险
        基于四个贡献因子：低频晃动、急加减速、横向晃动、环境温度
        """
        contributions = {}

        # 低频晃动贡献
        sway_rms = self._calculate_rms(self._vertical_vibration_history)
        sway_contribution = min(sway_rms / 0.5, 1.0) * self.SWAY_WEIGHT
        contributions["低频晃动"] = sway_contribution

        # 急加减速贡献
        accel_count = sum(1 for v in self._longitudinal_jerk_history if abs(v) > self.LONGITUDINAL_JERK_SICKNESS_THRESHOLD)
        total_count = max(len(self._longitudinal_jerk_history), 1)
        accel_ratio = accel_count / total_count
        accel_contribution = min(accel_ratio / 0.2, 1.0) * self.ACCEL_WEIGHT
        contributions["急加减速"] = accel_contribution

        # 横向晃动贡献
        lateral_count = sum(1 for v in self._lateral_jerk_history if abs(v) > self.LATERAL_JERK_SICKNESS_THRESHOLD)
        lateral_total = max(len(self._lateral_jerk_history), 1)
        lateral_ratio = lateral_count / lateral_total
        lateral_contribution = min(lateral_ratio / 0.15, 1.0) * self.LATERAL_WEIGHT
        contributions["横向晃动"] = lateral_contribution

        # 环境温度贡献
        temp_contribution = 0.0
        if cabin:
            if cabin.cabin_temp_c > self.TEMP_HIGH_UNCOMFORTABLE_C or cabin.cabin_temp_c < self.TEMP_LOW_UNCOMFORTABLE_C:
                temp_contribution = self.TEMP_WEIGHT
        contributions["环境温度"] = temp_contribution

        # 计算总晕车指数
        sickness_index = sum(contributions.values())
        primary_factor = max(contributions, key=contributions.get) if contributions else "未知"

        return sickness_index, primary_factor

    def _calculate_rms(self, history: deque) -> float:
        """计算RMS值"""
        if not history:
            return 0.0
        squared_sum = sum(v * v for v in history)
        return math.sqrt(squared_sum / len(history))

    def _apply_motion_sickness_protection(self):
        """应用晕车防护措施"""
        # 向MCC发送强制最平顺模式
        constraints = ComfortConstraints(
            max_longitudinal_jerk_ms3=2.0,
            max_lateral_jerk_ms3=1.5,
            suggested_suspension_mode=SuspensionMode.COMFORT,
            global_smooth_factor=0.6
        )
        self._publish_to_mcc("comfort_constraints", constraints)

        # 增强通风
        self._publish_to_body("ventilation_boost", {"action": "enhance"})

        # 严重时建议停车休息
        if self._sickness_index_smoothed > self.CRITICAL_SICKNESS_THRESHOLD:
            self._publish_to_bus("suggest_pull_over", {"reason": "晕车风险极高"})

        self._log_event("SICKNESS_PROTECTION", {
            "sickness_index": self._sickness_index_smoothed
        })

    # ========== 常规舒适度评估 ==========
    def _evaluate_comfort_metrics(self, dynamics: VehicleDynamics, cabin: Optional[CabinEnvironment]):
        """评估各维度舒适度指标"""
        thresholds = COMFORT_THRESHOLDS.get(self._current_style, COMFORT_THRESHOLDS[DrivingStyle.STANDARD])
        exceeded = []

        current_values = {
            "纵向冲击度": dynamics.longitudinal_accel_ms2,
            "横向冲击度": dynamics.lateral_accel_ms2,
            "垂向振动": dynamics.vertical_accel_ms2,
            "横摆角速度变化率": dynamics.yaw_rate_rads,
        }

        for metric, current in current_values.items():
            key_map = {
                "纵向冲击度": "max_longitudinal_jerk_ms3",
                "横向冲击度": "max_lateral_jerk_ms3",
                "垂向振动": "max_vertical_vibration_rms",
                "横摆角速度变化率": "max_yaw_rate_change",
            }
            threshold = thresholds.get(key_map.get(metric, ""), 999.0)
            if current > threshold:
                exceeded.append(metric)

        if exceeded:
            if self.state != ComfortState.COMFORT_DEGRADING:
                self.state = ComfortState.COMFORT_DEGRADING
            corrections = self._calculate_corrections(exceeded, current_values, thresholds)
            self._publish_to_mcc("comfort_constraints", corrections)
            self._last_constraints = corrections
        elif self.state == ComfortState.COMFORT_DEGRADING:
            self.state = ComfortState.NORMAL_EVALUATION
            self._send_comfort_recovery()

    def _calculate_corrections(self, exceeded: List[str], current_values: Dict[str, float],
                               thresholds: Dict[str, float]) -> ComfortConstraints:
        """计算舒适度修正约束"""
        constraints = ComfortConstraints()

        key_map = {
            "纵向冲击度": ("max_longitudinal_jerk_ms3", "max_longitudinal_jerk_ms3"),
            "横向冲击度": ("max_lateral_jerk_ms3", "max_lateral_jerk_ms3"),
            "垂向振动": ("max_vertical_vibration_rms", "max_vertical_vibration_rms"),
            "横摆角速度变化率": ("max_yaw_rate_change", "max_yaw_rate_change"),
        }

        for metric in exceeded:
            current = current_values.get(metric, 0.0)
            threshold_key = key_map.get(metric, ("", ""))[1]
            threshold = thresholds.get(threshold_key, current)
            if threshold > 0:
                exceed_ratio = (current - threshold) / threshold
                tightening = min(exceed_ratio * 2, self.MAX_CORRECTION_TIGHTENING)
                corrected = threshold * (1 - tightening)

                if metric == "纵向冲击度":
                    constraints.max_longitudinal_jerk_ms3 = corrected
                elif metric == "横向冲击度":
                    constraints.max_lateral_jerk_ms3 = corrected
                elif metric == "垂向振动":
                    constraints.target_vertical_vibration_rms = corrected

        constraints.global_smooth_factor = self.GLOBAL_SMOOTH_FACTOR
        return constraints

    def _send_base_comfort_constraints(self):
        """向MCC发送当前风格的基础舒适度约束"""
        thresholds = COMFORT_THRESHOLDS.get(self._current_style, COMFORT_THRESHOLDS[DrivingStyle.STANDARD])
        constraints = ComfortConstraints(
            max_longitudinal_jerk_ms3=thresholds.get("max_longitudinal_jerk_ms3", 3.5),
            max_lateral_jerk_ms3=thresholds.get("max_lateral_jerk_ms3", 2.5),
            target_vertical_vibration_rms=thresholds.get("max_vertical_vibration_rms", 0.5),
            suggested_suspension_mode=SuspensionMode.NORMAL,
            global_smooth_factor=1.0
        )
        self._publish_to_mcc("comfort_constraints", constraints)
        self._last_constraints = constraints

    def _send_comfort_recovery(self):
        """发送舒适度恢复指令"""
        thresholds = COMFORT_THRESHOLDS.get(self._current_style, COMFORT_THRESHOLDS[DrivingStyle.STANDARD])
        constraints = ComfortConstraints(
            max_longitudinal_jerk_ms3=thresholds.get("max_longitudinal_jerk_ms3", 3.5),
            max_lateral_jerk_ms3=thresholds.get("max_lateral_jerk_ms3", 2.5),
            target_vertical_vibration_rms=thresholds.get("max_vertical_vibration_rms", 0.5),
            suggested_suspension_mode=SuspensionMode.NORMAL,
            global_smooth_factor=1.0
        )
        self._publish_to_mcc("comfort_recovery", constraints)
        self._last_constraints = constraints

    # ========== 状态上报 ==========
    def _report_comfort_status(self):
        """周期性舒适度状态上报"""
        report = ComfortEvaluationReport(
            current_comfort_score=1.0 - self._sickness_index_smoothed,
            active_protections=[self.state.value]
        )
        self._publish_to_bus("comfort_evaluation_report", report)

    # ========== 查询接口 ==========
    def get_state(self) -> ComfortState:
        return self.state

    def get_sickness_index(self) -> float:
        return self._sickness_index_smoothed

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
            "state": self.state.value,
            "current_style": self._current_style.value,
            "sickness_index": self._sickness_index_smoothed,
        }

    def emergency_shutdown(self):
        self.state = ComfortState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留最后有效约束参数")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 乘客舒适度评估与调节单元 (ad-ecc-47) 演示")
    print("=" * 70)

    unit = PassengerComfortUnit()

    # 模拟回调
    def mock_dynamics():
        return VehicleDynamics(
            longitudinal_accel_ms2=2.8,
            lateral_accel_ms2=1.0,
            vertical_accel_ms2=0.2,
            yaw_rate_rads=0.3,
            speed_kmh=60.0
        )

    def mock_style():
        return DrivingStylePreference(style=DrivingStyle.COMFORT)

    def mock_road():
        return RoadQualityInfo(
            road_type="沥青",
            smoothness_score=RoadQuality.GOOD,
            bump_index=0.1
        )

    def mock_cabin():
        return CabinEnvironment(cabin_temp_c=24.0)

    unit.set_vehicle_dynamics_query(mock_dynamics)
    unit.set_driving_style_query(mock_style)
    unit.set_road_quality_query(mock_road)
    unit.set_cabin_environment_query(mock_cabin)

    print_separator("STEP 1: 正常评估舒适度")
    unit.run_evaluation_cycle()
    print(f"  状态: {unit.state.value}")
    print(f"  晕车指数: {unit.get_sickness_index():.2f}")

    print_separator("STEP 2: 模拟冲击度超标")
    unit.set_vehicle_dynamics_query(lambda: VehicleDynamics(
        longitudinal_accel_ms2=4.0,
        lateral_accel_ms2=2.0,
        vertical_accel_ms2=0.4,
        yaw_rate_rads=0.6,
        speed_kmh=60.0
    ))
    unit.run_evaluation_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 紧急熔断")
    unit.emergency_shutdown()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 乘客舒适度评估与调节单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-47 乘客舒适度评估与调节单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(style=DrivingStyle.STANDARD, long_accel=0.5, lat_accel=0.3,
                       vertical=0.1, speed=60.0, road_quality=RoadQuality.GOOD,
                       bump_index=0.1, cabin_temp=22.0):
            u = PassengerComfortUnit()
            u.set_vehicle_dynamics_query(lambda: VehicleDynamics(
                longitudinal_accel_ms2=long_accel,
                lateral_accel_ms2=lat_accel,
                vertical_accel_ms2=vertical,
                yaw_rate_rads=0.2,
                speed_kmh=speed
            ))
            u.set_driving_style_query(lambda: DrivingStylePreference(style=style))
            u.set_road_quality_query(lambda: RoadQualityInfo(
                road_type="沥青",
                smoothness_score=road_quality,
                bump_index=bump_index
            ))
            u.set_cabin_environment_query(lambda: CabinEnvironment(cabin_temp_c=cabin_temp))
            return u

        # TC-47-01: 冲击度超标触发舒适度劣化
        print("\n[TC-47-01] 平顺风格+冲击度超标 → COMFORT_DEGRADING")
        try:
            u = setup_unit(style=DrivingStyle.COMFORT, long_accel=4.0)
            u.run_evaluation_cycle()
            u.run_evaluation_cycle()
            assert u.state == ComfortState.COMFORT_DEGRADING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-47-02: 恶劣路面触发适应
        print("\n[TC-47-02] 颠簸路面 → ROUGH_ROAD_ADAPT")
        try:
            u = setup_unit(road_quality=RoadQuality.POOR, bump_index=0.85)
            u.run_evaluation_cycle()
            assert u.state == ComfortState.ROUGH_ROAD_ADAPT
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-47-03: 路面恢复后解除适应
        print("\n[TC-47-03] 路面恢复 → 解除ROUGH_ROAD_ADAPT")
        try:
            u = setup_unit(road_quality=RoadQuality.POOR, bump_index=0.85)
            u.run_evaluation_cycle()
            assert u.state == ComfortState.ROUGH_ROAD_ADAPT
            # 恢复路面
            u.set_road_quality_query(lambda: RoadQualityInfo(
                road_type="沥青", smoothness_score=RoadQuality.GOOD, bump_index=0.1
            ))
            u.run_evaluation_cycle()
            assert u.state == ComfortState.NORMAL_EVALUATION
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-47-04: 风格切换更新约束
        print("\n[TC-47-04] 风格从平顺切换到高效 → 更新约束")
        try:
            u = setup_unit(style=DrivingStyle.COMFORT)
            u.run_evaluation_cycle()
            # 切换风格
            u.set_driving_style_query(lambda: DrivingStylePreference(style=DrivingStyle.EFFICIENT))
            u.run_evaluation_cycle()
            assert u._current_style == DrivingStyle.EFFICIENT
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-47-05: 晕车风险随冲击度累积上升
        print("\n[TC-47-05] 连续高冲击度 → 晕车指数上升")
        try:
            u = setup_unit(long_accel=5.0, lat_accel=3.0, vertical=0.6)
            for _ in range(10):
                u.run_evaluation_cycle()
            assert u.get_sickness_index() > 0.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-47-06: 紧急熔断
        print("\n[TC-47-06] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == ComfortState.SYSTEM_PAUSED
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