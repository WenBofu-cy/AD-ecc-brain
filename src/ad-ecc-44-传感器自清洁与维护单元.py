#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-44
模块名称: 传感器自清洁与维护单元
所属分区: 六、系统运维与传感器健康管理
核心职责: 持续监控各外部感知传感器（摄像头、激光雷达、毫米波雷达、超声波传感器）的
          视野状态与表面清洁度，在检测到遮挡、污渍、积雪、结冰或水膜时，自动触发对应
          的清洁流程（高压喷嘴清洗、加热除冰、雨刮擦拭等）。在清洁无法恢复传感器性能时，
          执行传感器降级策略并上报告警，确保自动驾驶系统在任何天气与路况下均能获得可靠
          的感知输入。

依赖模块:
    ECC-01(情境解析模块，提供各传感器的感知质量反馈与遮挡检测),
    ECC-17(车辆基础状态感知单元，提供车外温度、雨量、车速等环境数据),
    ECC-04(心智模拟模块，可选参考传感器降级对决策的影响),
    ECC-12(资源调度模块，接收传感器降级告警与状态上报)
被依赖模块:
    ECC-01(情境解析模块，消费传感器状态恢复通知),
    ECC-08(元认知模块，消费传感器降级信息用于置信度计算),
    ECC-12(资源调度模块，消费传感器降级告警进行全局调度)

安全约束:
  S-01: 清洁动作不得对传感器表面造成物理损伤（如高压水流压力不超过传感器设计极限）
  S-02: 车速超过120km/h时，禁止使用高压喷淋清洁，防止水流影响其他车辆或行人
  S-03: 冬季模式下，传感器加热器须在车外温度低于2°C时自动开启，不可依赖人工干预
  S-04: 连续清洁失败达到上限后，必须执行传感器降级，不得无限循环清洁
  S-05: 传感器降级信息必须实时通知 ECC-08 元认知模块更新置信度，并影响后续决策
  S-06: 清洁液位低于10%时须立即告警，避免清洁功能完全失效
  S-07: 所有传感器清洁、降级、恢复事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class CleaningState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    CLEANING_IN_PROGRESS = "cleaning_in_progress"
    POST_CLEAN_EVALUATION = "post_clean_evaluation"
    SENSOR_DEGRADED = "sensor_degraded"
    WINTER_HEATING_MODE = "winter_heating_mode"
    SYSTEM_PAUSED = "system_paused"


class SensorType(Enum):
    CAMERA = "摄像头"
    LIDAR = "激光雷达"
    RADAR = "毫米波雷达"
    ULTRASONIC = "超声波传感器"


class CleaningMethod(Enum):
    HIGH_PRESSURE_WASH = "高压喷嘴清洗"
    COMPRESSED_AIR = "压缩空气干燥"
    HEATING_DEICE = "加热除冰"
    WIPER_WIPE = "雨刮擦拭"
    ROTARY_WASH = "旋转清洗"
    INTERNAL_HEATING = "内部加热除雾"
    HEATING_MELT = "加热融冰"


class BlockageType(Enum):
    RAIN_FILM = "雨滴/水膜"
    MUD_STAIN = "泥浆/污渍"
    FROST_SNOW = "冰霜/积雪"
    SNOW_MUD = "积雪/泥浆"
    INTERNAL_CONDENSATION = "内部冷凝"
    ICE_LAYER = "积雪/冰层"
    MUD_WATER = "泥水/污渍"


# ==================== 数据结构 ====================

@dataclass
class SensorStatus:
    sensor_id: str = ""
    sensor_type: SensorType = SensorType.CAMERA
    confidence: float = 1.0
    blockage_detected: bool = False
    blockage_type: str = ""
    dirt_detected: bool = False
    visibility_obstruction_pct: float = 0.0
    data_quality_score: float = 1.0


@dataclass
class EnvironmentalConditions:
    outside_temp_c: float = 25.0
    rain_intensity: str = "无"
    vehicle_speed_kmh: float = 0.0
    mud_snow_detected: bool = False
    air_quality: str = "良好"


@dataclass
class SensorSelfDiagnosis:
    sensor_id: str = ""
    hardware_status: str = "正常"
    heater_status: str = "正常"
    washer_fluid_remaining_pct: float = 100.0
    wiper_status: str = "正常"


@dataclass
class CleaningFeedback:
    sensor_id: str = ""
    cleaning_completed: bool = True
    cleaning_type: str = ""
    execution_duration_s: float = 0.0
    success: bool = True


@dataclass
class CleaningCommand:
    sensor_id: str = ""
    cleaning_methods: List[CleaningMethod] = field(default_factory=list)
    intensity: str = "标准"
    execution_timeout_s: float = 5.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class SensorRecoveryNotice:
    sensor_id: str = ""
    recovered_confidence: float = 1.0
    needs_recalibration: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class SensorDegradationAlert:
    sensor_id: str = ""
    degradation_reason: str = ""
    current_quality_score: float = 0.0
    suggested_confidence_adjustment: float = 0.5
    timestamp: float = field(default_factory=time.time)


@dataclass
class WasherFluidLowAlert:
    fluid_type: str = "清洗液"
    remaining_capacity_pct: float = 0.0
    estimated_remaining_uses: int = 0
    timestamp: float = field(default_factory=time.time)


@dataclass
class SensorHealthReport:
    sensors: List[Dict[str, Any]] = field(default_factory=list)
    overall_status: str = "正常"
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class SensorCleaningUnit:

    CLEAN_RETRY_INTERVAL_S = 5.0
    LOW_TEMP_THRESHOLD_C = 2.0
    WASHER_FLUID_LOW_WARN_PCT = 10.0
    CAMERA_BLOCKAGE_THRESHOLD = 0.3
    LIDAR_DENSITY_DROP_THRESHOLD = 0.3
    HIGH_SPEED_LIMIT_KMH = 120.0
    HIGH_SPEED_RECOVER_KMH = 100.0
    POST_CLEAN_EVALUATION_DELAY_S = 0.5
    EXTREME_WEATHER_CLEAN_INTERVAL_S = 2.0
    REPORT_INTERVAL_SEC = 10.0

    # 各传感器类型最大连续清洁次数（毫米波雷达无限）
    MAX_CLEAN_COUNTS = {
        SensorType.CAMERA: 3,
        SensorType.LIDAR: 3,
        SensorType.RADAR: 999,
        SensorType.ULTRASONIC: 2,
    }

    # 降级后置信度权重
    DEGRADED_CONFIDENCE = {
        SensorType.CAMERA: 0.3,
        SensorType.LIDAR: 0.1,
        SensorType.RADAR: 0.5,
        SensorType.ULTRASONIC: 0.0,
    }

    def __init__(self):
        self.module_id = "ad-ecc-44"
        self.module_name = "传感器自清洁与维护单元"
        self.version = "V1.0"

        self.state = CleaningState.NORMAL_MONITOR
        self._cleaning_state: Dict[str, Dict[str, Any]] = {}
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_sensor_statuses = None
        self._query_environmental_conditions = None
        self._query_sensor_diagnosis = None
        self._query_cleaning_feedback = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_sensor_statuses_query(self, callback):
        self._query_sensor_statuses = callback

    def set_environmental_conditions_query(self, callback):
        self._query_environmental_conditions = callback

    def set_sensor_diagnosis_query(self, callback):
        self._query_sensor_diagnosis = callback

    def set_cleaning_feedback_query(self, callback):
        self._query_cleaning_feedback = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_cleaning_cycle(self):
        if self.state == CleaningState.SYSTEM_PAUSED:
            return

        now = time.time()

        env = self._query_environmental_conditions() if self._query_environmental_conditions else None
        if env:
            self._manage_winter_mode(env)
            self._check_extreme_weather_preclean(env)

        sensors = self._query_sensor_statuses() if self._query_sensor_statuses else []
        for sensor in sensors:
            self._evaluate_sensor(sensor, env, now)

        feedback = self._query_cleaning_feedback() if self._query_cleaning_feedback else None
        if feedback and self.state == CleaningState.CLEANING_IN_PROGRESS:
            self._evaluate_cleaning_result(feedback)

        diagnoses = self._query_sensor_diagnosis() if self._query_sensor_diagnosis else []
        self._check_washer_fluid(diagnoses)

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_sensor_health()

    # ========== 冬季模式管理 ==========
    def _manage_winter_mode(self, env: EnvironmentalConditions):
        if env.outside_temp_c < self.LOW_TEMP_THRESHOLD_C:
            if self.state != CleaningState.WINTER_HEATING_MODE:
                self.state = CleaningState.WINTER_HEATING_MODE
                self._log_event("WINTER_MODE_ON", {"temp": env.outside_temp_c})
                self._publish("heater_control", {"action": "all_on"})
        elif env.outside_temp_c >= self.LOW_TEMP_THRESHOLD_C + 1.0:
            if self.state == CleaningState.WINTER_HEATING_MODE:
                self.state = CleaningState.NORMAL_MONITOR
                self._log_event("WINTER_MODE_OFF", {"temp": env.outside_temp_c})
                self._publish("heater_control", {"action": "all_off"})

    def _check_extreme_weather_preclean(self, env: EnvironmentalConditions):
        if env.rain_intensity in ["大雨", "暴雨"] or env.mud_snow_detected:
            for sensor_id in ["camera_front", "lidar_main"]:
                self._ensure_cleaning_state(sensor_id)
                cs = self._cleaning_state[sensor_id]
                if not cs["degraded"]:
                    self._execute_cleaning(sensor_id, [CleaningMethod.HIGH_PRESSURE_WASH])

    # ========== 传感器状态评估 ==========
    def _evaluate_sensor(self, sensor: SensorStatus, env: Optional[EnvironmentalConditions], now: float):
        self._ensure_cleaning_state(sensor.sensor_id)
        cs = self._cleaning_state[sensor.sensor_id]

        if cs["degraded"]:
            return

        needs_cleaning = sensor.blockage_detected or sensor.data_quality_score < 0.5
        if not needs_cleaning:
            return

        if now - cs["last_clean_time"] < self.CLEAN_RETRY_INTERVAL_S:
            return

        methods = self._determine_cleaning_methods(sensor, env)
        if methods:
            self.state = CleaningState.CLEANING_IN_PROGRESS
            cs["clean_count"] += 1
            cs["last_clean_time"] = now
            self._execute_cleaning(sensor.sensor_id, methods)

    def _ensure_cleaning_state(self, sensor_id: str):
        if sensor_id not in self._cleaning_state:
            self._cleaning_state[sensor_id] = {
                "clean_count": 0, "last_clean_time": 0, "degraded": False
            }

    def _determine_cleaning_methods(self, sensor: SensorStatus,
                                     env: Optional[EnvironmentalConditions]) -> List[CleaningMethod]:
        blockage = sensor.blockage_type if sensor.blockage_detected else ""
        default_methods = self._get_default_methods(sensor.sensor_type, blockage)

        if env and env.vehicle_speed_kmh > self.HIGH_SPEED_LIMIT_KMH:
            allowed = {CleaningMethod.COMPRESSED_AIR, CleaningMethod.HEATING_DEICE,
                       CleaningMethod.HEATING_MELT, CleaningMethod.INTERNAL_HEATING}
            return [m for m in default_methods if m in allowed]

        return default_methods

    def _get_default_methods(self, sensor_type: SensorType, blockage: str) -> List[CleaningMethod]:
        if sensor_type == SensorType.CAMERA:
            if "冰霜" in blockage or "积雪" in blockage:
                return [CleaningMethod.HEATING_DEICE, CleaningMethod.HIGH_PRESSURE_WASH]
            elif "泥浆" in blockage:
                return [CleaningMethod.HIGH_PRESSURE_WASH, CleaningMethod.WIPER_WIPE]
            else:
                return [CleaningMethod.HIGH_PRESSURE_WASH, CleaningMethod.COMPRESSED_AIR]
        elif sensor_type == SensorType.LIDAR:
            if "积雪" in blockage or "冰" in blockage:
                return [CleaningMethod.HEATING_DEICE, CleaningMethod.ROTARY_WASH]
            elif "冷凝" in blockage:
                return [CleaningMethod.INTERNAL_HEATING]
            else:
                return [CleaningMethod.ROTARY_WASH]
        elif sensor_type == SensorType.RADAR:
            return [CleaningMethod.HEATING_MELT]
        elif sensor_type == SensorType.ULTRASONIC:
            return [CleaningMethod.HIGH_PRESSURE_WASH]
        return []

    # ========== 清洁执行 ==========
    def _execute_cleaning(self, sensor_id: str, methods: List[CleaningMethod]):
        timeout = 5.0
        for method in methods:
            if method == CleaningMethod.HEATING_DEICE:
                timeout = max(timeout, 5.0)
            elif method == CleaningMethod.INTERNAL_HEATING:
                timeout = max(timeout, 30.0)
            elif method == CleaningMethod.ROTARY_WASH:
                timeout = max(timeout, 1.5)

        command = CleaningCommand(
            sensor_id=sensor_id,
            cleaning_methods=methods,
            execution_timeout_s=timeout
        )
        self._publish("cleaning_command", command)
        self._log_event("CLEANING_STARTED", {
            "sensor_id": sensor_id,
            "methods": [m.value for m in methods]
        })

    # ========== 清洁后评估 ==========
    def _evaluate_cleaning_result(self, feedback: CleaningFeedback):
        self.state = CleaningState.POST_CLEAN_EVALUATION
        time.sleep(self.POST_CLEAN_EVALUATION_DELAY_S)

        sensors = self._query_sensor_statuses() if self._query_sensor_statuses else []
        target_sensor = next((s for s in sensors if s.sensor_id == feedback.sensor_id), None)
        cs = self._cleaning_state.get(feedback.sensor_id, {"clean_count": 0, "degraded": False})
        sensor_type = target_sensor.sensor_type if target_sensor else SensorType.CAMERA

        if target_sensor and target_sensor.data_quality_score >= 0.7:
            cs["clean_count"] = 0
            if self.state != CleaningState.WINTER_HEATING_MODE:
                self.state = CleaningState.NORMAL_MONITOR
            recovery = SensorRecoveryNotice(
                sensor_id=feedback.sensor_id,
                recovered_confidence=target_sensor.confidence
            )
            self._publish("sensor_recovery_notice", recovery)
            self._log_event("CLEANING_SUCCESS", {"sensor_id": feedback.sensor_id})
        else:
            max_cleans = self.MAX_CLEAN_COUNTS.get(sensor_type, 3)
            if cs["clean_count"] < max_cleans:
                if self.state != CleaningState.WINTER_HEATING_MODE:
                    self.state = CleaningState.NORMAL_MONITOR
            else:
                if sensor_type == SensorType.RADAR:
                    # 毫米波雷达仅降低权重，不降级
                    self._log_event("RADAR_WEIGHT_REDUCED", {"sensor_id": feedback.sensor_id})
                    if self.state != CleaningState.WINTER_HEATING_MODE:
                        self.state = CleaningState.NORMAL_MONITOR
                    return

                self.state = CleaningState.SENSOR_DEGRADED
                cs["degraded"] = True
                alert = SensorDegradationAlert(
                    sensor_id=feedback.sensor_id,
                    degradation_reason=f"连续{cs['clean_count']}次清洁失败",
                    current_quality_score=target_sensor.data_quality_score if target_sensor else 0.0,
                    suggested_confidence_adjustment=self.DEGRADED_CONFIDENCE.get(sensor_type, 0.5)
                )
                self._publish("sensor_degradation_alert", alert)
                self._log_event("SENSOR_DEGRADED", {
                    "sensor_id": feedback.sensor_id,
                    "clean_attempts": cs["clean_count"]
                })

    # ========== 清洗液管理 ==========
    def _check_washer_fluid(self, diagnoses: List[SensorSelfDiagnosis]):
        for diag in diagnoses:
            if diag.washer_fluid_remaining_pct < self.WASHER_FLUID_LOW_WARN_PCT:
                alert = WasherFluidLowAlert(
                    fluid_type="清洗液",
                    remaining_capacity_pct=diag.washer_fluid_remaining_pct,
                    estimated_remaining_uses=int(diag.washer_fluid_remaining_pct / 2)
                )
                self._publish("washer_fluid_low_alert", alert)
                self._log_event("WASHER_FLUID_LOW", {"remaining_pct": diag.washer_fluid_remaining_pct})

    # ========== 周期性状态上报 ==========
    def _report_sensor_health(self):
        sensors = self._query_sensor_statuses() if self._query_sensor_statuses else []
        health_data = []
        for s in sensors:
            cs = self._cleaning_state.get(s.sensor_id, {})
            health_data.append({
                "sensor_id": s.sensor_id,
                "type": s.sensor_type.value,
                "cleanliness": "清洁" if s.data_quality_score >= 0.7 else "脏污",
                "degraded": cs.get("degraded", False),
                "last_clean_time": cs.get("last_clean_time", 0),
                "quality_score": s.data_quality_score
            })

        report = SensorHealthReport(
            sensors=health_data,
            overall_status="正常" if all(h["quality_score"] >= 0.7 for h in health_data) else "部分降级"
        )
        self._publish("sensor_health_report", report)

    # ========== 辅助方法 ==========
    def _publish(self, topic: str, data: Any):
        if self._publish_to_bus:
            self._publish_to_bus(topic, data)

    # ========== 查询接口 ==========
    def get_state(self) -> CleaningState:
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
        return {
            "state": self.state.value,
            "tracked_sensors": len(self._cleaning_state),
            "degraded_sensors": sum(1 for cs in self._cleaning_state.values() if cs.get("degraded"))
        }

    def emergency_shutdown(self):
        self.state = CleaningState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停清洁")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 传感器自清洁与维护单元 (ad-ecc-44) 演示")
    print("=" * 70)

    unit = SensorCleaningUnit()

    clean_count = [0]
    quality_values = [0.2, 0.2, 0.2, 0.4, 0.9]

    def mock_sensor_statuses():
        idx = min(clean_count[0], len(quality_values) - 1)
        return [
            SensorStatus(
                sensor_id="camera_front",
                sensor_type=SensorType.CAMERA,
                blockage_detected=True,
                blockage_type="泥浆/污渍",
                data_quality_score=quality_values[idx]
            )
        ]

    def mock_environment():
        return EnvironmentalConditions(
            outside_temp_c=25.0,
            rain_intensity="无",
            vehicle_speed_kmh=60.0
        )

    def mock_diagnosis():
        return [SensorSelfDiagnosis(
            sensor_id="camera_front",
            washer_fluid_remaining_pct=85.0
        )]

    unit.set_sensor_statuses_query(mock_sensor_statuses)
    unit.set_environmental_conditions_query(mock_environment)
    unit.set_sensor_diagnosis_query(mock_diagnosis)

    print_separator("STEP 1: 检测到摄像头泥浆遮挡，触发清洁")
    for i in range(5):
        clean_count[0] = i
        feedback = CleaningFeedback(
            sensor_id="camera_front",
            cleaning_completed=True,
            cleaning_type="高压清洗+雨刮",
            success=quality_values[i] < 0.7
        ) if i > 0 else None
        unit.set_cleaning_feedback_query(lambda f=feedback: f)
        unit.run_cleaning_cycle()
        cs = unit._cleaning_state.get("camera_front", {})
        print(f"  第{i+1}次: 状态={unit.state.value}, 清洁次数={cs.get('clean_count', 0)}, 降级={cs.get('degraded', False)}")

    print("\n✅ 传感器自清洁与维护单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-44 传感器自清洁与维护单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(blockage=False, quality=1.0, temp=25.0, speed=60.0):
            u = SensorCleaningUnit()
            u.set_sensor_statuses_query(lambda: [
                SensorStatus(
                    sensor_id="camera_front",
                    sensor_type=SensorType.CAMERA,
                    blockage_detected=blockage,
                    blockage_type="泥浆/污渍" if blockage else "",
                    data_quality_score=quality
                )
            ])
            u.set_environmental_conditions_query(lambda: EnvironmentalConditions(
                outside_temp_c=temp,
                vehicle_speed_kmh=speed
            ))
            u.set_sensor_diagnosis_query(lambda: [SensorSelfDiagnosis(
                sensor_id="camera_front",
                washer_fluid_remaining_pct=85.0
            )])
            u.set_cleaning_feedback_query(lambda: None)
            return u

        print("\n[TC-44-01] 遮挡触发清洁")
        try:
            u = setup_unit(blockage=True, quality=0.2)
            u.run_cleaning_cycle()
            assert u.state == CleaningState.CLEANING_IN_PROGRESS
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-02] 质量正常不触发清洁")
        try:
            u = setup_unit(blockage=False, quality=0.9)
            u.run_cleaning_cycle()
            assert u.state == CleaningState.NORMAL_MONITOR
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-03] 连续3次清洁失败触发降级")
        try:
            u = setup_unit(blockage=True, quality=0.2)
            u._cleaning_state["camera_front"] = {"clean_count": 3, "last_clean_time": 0, "degraded": False}
            u.set_cleaning_feedback_query(lambda: CleaningFeedback(
                sensor_id="camera_front",
                cleaning_completed=True,
                success=False
            ))
            u.state = CleaningState.CLEANING_IN_PROGRESS
            u.run_cleaning_cycle()
            assert u._cleaning_state["camera_front"]["degraded"] == True
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-04] 低温自动开启冬季模式")
        try:
            u = setup_unit(temp=-5.0)
            u.run_cleaning_cycle()
            assert u.state == CleaningState.WINTER_HEATING_MODE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-05] 高速禁止喷淋")
        try:
            u = setup_unit(blockage=True, quality=0.2, speed=130.0)
            methods = u._determine_cleaning_methods(
                SensorStatus(sensor_id="camera_front", sensor_type=SensorType.CAMERA,
                            blockage_detected=True, blockage_type="泥浆/污渍"),
                EnvironmentalConditions(vehicle_speed_kmh=130.0)
            )
            assert CleaningMethod.HIGH_PRESSURE_WASH not in methods
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-06] 毫米波雷达清洁失败不降级")
        try:
            u = SensorCleaningUnit()
            u.set_sensor_statuses_query(lambda: [
                SensorStatus(sensor_id="radar_front", sensor_type=SensorType.RADAR,
                            blockage_detected=True, data_quality_score=0.3)
            ])
            u.set_environmental_conditions_query(lambda: EnvironmentalConditions())
            u.set_sensor_diagnosis_query(lambda: [])
            u._cleaning_state["radar_front"] = {"clean_count": 10, "last_clean_time": 0, "degraded": False}
            u.set_cleaning_feedback_query(lambda: CleaningFeedback(
                sensor_id="radar_front", cleaning_completed=True, success=False
            ))
            u.state = CleaningState.CLEANING_IN_PROGRESS
            u.run_cleaning_cycle()
            assert u._cleaning_state["radar_front"]["degraded"] == False
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-44-07] 紧急熔断")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == CleaningState.SYSTEM_PAUSED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()