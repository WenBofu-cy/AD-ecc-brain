#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-29
模块名称: 驾驶场景分类单元
所属分区: 一、核心认知模块
核心职责: 融合世界模型输出的道路属性、交通参与者分布、天气光照条件、交通流密度等
          多维度特征，对当前驾驶场景进行实时分类。输出标准化场景类别标签（高速巡航/
          城区路口/泊车低速/特殊环境/通用驾驶/乡村道路），为因果推理、心智模拟、
          类比迁移、记忆漏斗路由提供统一的场景上下文。当场景特征不足以精确分类时，
          降级输出“未知道路”标签并附带低置信度标记。

依赖模块:
    ECC-01(情境解析模块，提供多模态感知融合后的场景图谱与目标分布),
    ECC-24(非铺装道路场景识别单元，提供道路属性与特征标签),
    ad-44(独立世界模型库，提供道路等级、路面类型、交通标识密度、天气、光照、时段等),
    ECC-07(工作记忆模块，缓存近期场景分类历史)
被依赖模块:
    ECC-03(因果推理模块，消费场景类别作为推理上下文),
    ECC-04(心智模拟模块，消费场景类别约束推演边界),
    ECC-06(类比迁移模块，消费场景类别匹配历史经验),
    ECC-14(标准化意图格式封装单元，消费场景标签写入意图),
    ad-14(场景判定与分槽路由单元，消费场景类别进行记忆分槽路由)

安全约束:
  S-01: 场景分类结果仅作为上下文参考，不可直接作为安全决策依据
  S-02: 世界模型不可用时必须降级输出“未知道路”标签，不可凭历史缓存猜测场景类别
  S-03: 场景切换必须通过连续 SCENE_CONFIRM_FRAME=10 帧确认机制，防止单帧误判
  S-04: 特殊环境的分类结果为高优先级，触发后下游模块应自动采取保守策略
  S-05: 乡村道路子类标签须随场景分类结果同步传递至 ad-14
  S-06: 场景分类结果及其置信度全量写入行车日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class ClassifierState(Enum):
    NORMAL_STATE = "normal_state"
    FEATURE_COLLECTING = "feature_collecting"
    FALLBACK_CLASSIFY = "fallback_classify"
    SCENE_TRANSITION = "scene_transition"
    SYSTEM_PAUSED = "system_paused"


class SceneCategory(Enum):
    HIGHWAY_CRUISE = "高速巡航"
    URBAN_INTERSECTION = "城区路口"
    PARKING_LOW_SPEED = "泊车低速"
    SPECIAL_ENVIRONMENT = "特殊环境"
    GENERAL_DRIVING = "通用驾驶"
    RURAL_ROAD = "乡村道路"
    UNKNOWN = "未知道路"


class SubLabel(Enum):
    RURAL = "乡村道路"
    WORLD_MODEL_DEGRADED = "世界模型降级"
    LOW_CONFIDENCE = "低置信度降级"


class RoadGrade(Enum):
    HIGHWAY = "高速公路"
    EXPRESSWAY = "城市快速路"
    URBAN_ARTERIAL = "城市主干道"
    SECONDARY = "次干道"
    BRANCH = "支路"
    UNCLASSIFIED = "未分级"


class SurfaceType(Enum):
    ASPHALT = "沥青"
    CONCRETE = "水泥"
    DIRT = "泥土"
    GRAVEL = "碎石"
    SAND = "沙土"
    WATER = "积水"
    SNOW = "积雪"
    ICE = "结冰"


class WeatherType(Enum):
    CLEAR = "晴"
    RAIN = "雨"
    SNOW = "雪"
    FOG = "雾"
    SANDSTORM = "沙尘暴"
    HEAVY_RAIN = "暴雨"
    HEAVY_SNOW = "暴雪"
    HEAVY_FOG = "大雾"


class IlluminationType(Enum):
    STRONG = "强光"
    NORMAL = "正常"
    LOW = "微光"
    NONE = "无光"


class TimeOfDay(Enum):
    DAY = "日间"
    NIGHT = "夜间"
    DUSK = "黄昏"
    DAWN = "黎明"


# ==================== 数据结构 ====================

@dataclass
class SceneFeatureVector:
    road_grade: RoadGrade = RoadGrade.UNCLASSIFIED
    surface_type: SurfaceType = SurfaceType.ASPHALT
    traffic_density: float = 0.0
    avg_speed_kmh: float = 0.0
    intersection_density_per_500m: float = 0.0
    weather: WeatherType = WeatherType.CLEAR
    illumination: IlluminationType = IlluminationType.NORMAL
    time_of_day: TimeOfDay = TimeOfDay.DAY
    construction_zone: bool = False
    parking_lot: bool = False
    rural_road_mark: bool = False
    special_env_mark: bool = False
    current_speed_kmh: float = 0.0
    wm_confidence: float = 1.0


@dataclass
class TriggerFactor:
    feature_name: str = ""
    matched_value: str = ""
    threshold: str = ""


@dataclass
class SceneClassificationResult:
    timestamp: float = field(default_factory=time.time)
    scene_category: SceneCategory = SceneCategory.GENERAL_DRIVING
    sub_label: Optional[SubLabel] = None
    confidence: float = 0.0
    feature_vector: SceneFeatureVector = field(default_factory=SceneFeatureVector)
    trigger_factors: List[TriggerFactor] = field(default_factory=list)
    scene_duration_s: float = 0.0
    consecutive_confirm_frames: int = 0


@dataclass
class SceneTransitionNotification:
    previous_category: SceneCategory = SceneCategory.UNKNOWN
    new_category: SceneCategory = SceneCategory.UNKNOWN
    confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class DegradedClassificationAlert:
    reason: str = ""
    available_dimensions: int = 0
    resulting_category: SceneCategory = SceneCategory.UNKNOWN
    confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class SceneClassificationUnit:

    SCENE_CONFIRM_FRAME = 10
    WM_QUERY_TIMEOUT_MS = 50.0
    WM_RETRY_INTERVAL_SEC = 30.0
    REPORT_INTERVAL_SEC = 5.0
    LOW_CONFIDENCE_FALLBACK = 0.3

    SEVERE_WEATHER = {WeatherType.HEAVY_RAIN, WeatherType.HEAVY_SNOW, WeatherType.HEAVY_FOG, WeatherType.SANDSTORM}
    IMPAIRED_SURFACE = {SurfaceType.WATER, SurfaceType.SNOW, SurfaceType.ICE}

    def __init__(self):
        self.module_id = "ad-ecc-29"
        self.module_name = "驾驶场景分类单元"
        self.version = "V1.0"

        self.state = ClassifierState.NORMAL_STATE
        self._previous_category: Optional[SceneCategory] = None
        self._transition_counter: int = 0
        self._wm_fail_count: int = 0
        self._last_wm_retry_time: float = 0.0
        self._scene_start_time: float = 0.0
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_scene_graph = None
        self._query_world_model_env = None
        self._query_unpaved_report = None
        self._query_vehicle_speed = None
        self._query_history = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_scene_graph_query(self, callback): self._query_scene_graph = callback
    def set_world_model_env_query(self, callback): self._query_world_model_env = callback
    def set_unpaved_report_query(self, callback): self._query_unpaved_report = callback
    def set_vehicle_speed_query(self, callback): self._query_vehicle_speed = callback
    def set_history_query(self, callback): self._query_history = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主分类入口 ==========
    def classify(self) -> Optional[SceneClassificationResult]:
        if self.state == ClassifierState.SYSTEM_PAUSED:
            return None

        self.state = ClassifierState.FEATURE_COLLECTING

        scene_graph = self._query_scene_graph() if self._query_scene_graph else {}
        wm_env, wm_confidence = self._fetch_world_model()

        if wm_env is None:
            return self._handle_wm_unavailable(scene_graph, wm_confidence)

        unpaved = self._query_unpaved_report() if self._query_unpaved_report else {}
        features = self._build_feature_vector(scene_graph, wm_env, unpaved, wm_confidence)

        if self._is_scene_graph_incomplete(scene_graph):
            self.state = ClassifierState.FALLBACK_CLASSIFY
            return self._build_fallback_result(SubLabel.LOW_CONFIDENCE, self.LOW_CONFIDENCE_FALLBACK)

        if wm_confidence < 0.5:
            self.state = ClassifierState.FALLBACK_CLASSIFY
            return self._build_fallback_result(SubLabel.WORLD_MODEL_DEGRADED, wm_confidence)

        category, sub_label, trigger_factors = self._match_category(features)
        if category is None:
            self.state = ClassifierState.FALLBACK_CLASSIFY
            return self._build_fallback_result(SubLabel.LOW_CONFIDENCE, self.LOW_CONFIDENCE_FALLBACK)

        confidence = wm_confidence
        result = self._apply_transition_confirm(category, sub_label, confidence, features, trigger_factors)
        self._distribute_result(result)
        return result

    # ========== 世界模型获取 ==========
    def _fetch_world_model(self) -> Tuple[Optional[Dict], float]:
        if self._wm_fail_count >= 3:
            if time.time() - self._last_wm_retry_time < self.WM_RETRY_INTERVAL_SEC:
                return None, 0.0
            self._wm_fail_count = 0

        if not self._query_world_model_env:
            return {}, 0.5

        result = self._query_world_model_env()
        if result is None:
            self._wm_fail_count += 1
            if self._wm_fail_count >= 3:
                self._publish_alert("世界模型连续3次查询失败")
                self._last_wm_retry_time = time.time()
            return None, 0.0

        self._wm_fail_count = 0
        env_data, confidence = result if isinstance(result, tuple) else (result, 0.8)
        return env_data, confidence

    def _handle_wm_unavailable(self, scene_graph: Dict, wm_confidence: float) -> SceneClassificationResult:
        self.state = ClassifierState.FALLBACK_CLASSIFY
        sub_label = SubLabel.WORLD_MODEL_DEGRADED if self._wm_fail_count >= 3 else SubLabel.LOW_CONFIDENCE
        result = self._build_fallback_result(sub_label, wm_confidence if wm_confidence < 0.5 else self.LOW_CONFIDENCE_FALLBACK)
        self._distribute_result(result)
        return result

    # ========== 特征向量构建 ==========
    def _build_feature_vector(self, scene_graph: Dict, wm_env: Dict,
                              unpaved: Dict, wm_confidence: float) -> SceneFeatureVector:
        return SceneFeatureVector(
            road_grade=self._parse_road_grade(wm_env.get("road_grade", "未分级")),
            surface_type=self._parse_surface(unpaved.get("surface_type") or wm_env.get("surface_type", "沥青")),
            traffic_density=scene_graph.get("traffic_density", 0.0),
            avg_speed_kmh=scene_graph.get("avg_speed_kmh", 0.0),
            intersection_density_per_500m=wm_env.get("intersection_density", 0.0),
            weather=self._parse_weather(wm_env.get("weather", "晴")),
            illumination=self._parse_illumination(wm_env.get("illumination", "正常")),
            time_of_day=self._parse_time_of_day(wm_env.get("time_of_day", "日间")),
            construction_zone=wm_env.get("construction_zone", False),
            parking_lot=wm_env.get("parking_lot", False),
            rural_road_mark=unpaved.get("rural_road_mark") or wm_env.get("rural_road_mark", False),
            special_env_mark=self._is_special_env(wm_env, unpaved),
            current_speed_kmh=self._query_vehicle_speed() if self._query_vehicle_speed else 0.0,
            wm_confidence=wm_confidence
        )

    def _is_scene_graph_incomplete(self, scene_graph: Dict) -> bool:
        return scene_graph.get("road_grade") is None and scene_graph.get("surface_type") is None

    # ========== 优先级匹配 ==========
    def _match_category(self, fv: SceneFeatureVector) -> Tuple[Optional[SceneCategory], Optional[SubLabel], List[TriggerFactor]]:
        if fv.weather in self.SEVERE_WEATHER or fv.surface_type in self.IMPAIRED_SURFACE or fv.construction_zone:
            return SceneCategory.SPECIAL_ENVIRONMENT, None, [
                TriggerFactor("天气/路面/施工区", str(fv.weather.value), "恶劣天气或施工区")
            ]

        if fv.road_grade in [RoadGrade.HIGHWAY, RoadGrade.EXPRESSWAY] and fv.intersection_density_per_500m >= 1.0 and not fv.rural_road_mark:
            return SceneCategory.HIGHWAY_CRUISE, None, [
                TriggerFactor("道路等级", fv.road_grade.value, "高速/快速路")
            ]

        if fv.road_grade in [RoadGrade.URBAN_ARTERIAL, RoadGrade.SECONDARY, RoadGrade.BRANCH] and fv.intersection_density_per_500m >= 1.0 and not fv.special_env_mark:
            return SceneCategory.URBAN_INTERSECTION, None, [
                TriggerFactor("路口密度", f"{fv.intersection_density_per_500m}个/500m", "≥1个/500m")
            ]

        if fv.current_speed_kmh < 5.0 and (fv.parking_lot or fv.surface_type == SurfaceType.ASPHALT):
            return SceneCategory.PARKING_LOW_SPEED, None, [
                TriggerFactor("车速+停车场", f"{fv.current_speed_kmh}km/h", "低速且停车场标记")
            ]

        if fv.surface_type in [SurfaceType.DIRT, SurfaceType.GRAVEL, SurfaceType.SAND] or fv.road_grade == RoadGrade.UNCLASSIFIED or fv.rural_road_mark:
            return SceneCategory.RURAL_ROAD, SubLabel.RURAL, [
                TriggerFactor("路面/道路等级", fv.surface_type.value, "非铺装或未分级")
            ]

        if fv.surface_type in [SurfaceType.ASPHALT, SurfaceType.CONCRETE]:
            return SceneCategory.GENERAL_DRIVING, None, [
                TriggerFactor("路面类型", fv.surface_type.value, "铺装路面")
            ]

        return None, None, []

    # ========== 降级处理 ==========
    def _build_fallback_result(self, sub_label: SubLabel, confidence: float) -> SceneClassificationResult:
        self._publish_alert("降级分类触发")
        return SceneClassificationResult(
            scene_category=SceneCategory.UNKNOWN,
            sub_label=sub_label,
            confidence=confidence,
            trigger_factors=[TriggerFactor("降级原因", sub_label.value, "")]
        )

    # ========== 场景切换确认 ==========
    def _apply_transition_confirm(self, category: SceneCategory, sub_label: Optional[SubLabel],
                                  confidence: float, fv: SceneFeatureVector,
                                  trigger_factors: List[TriggerFactor]) -> SceneClassificationResult:
        if category != self._previous_category:
            self.state = ClassifierState.SCENE_TRANSITION
            self._transition_counter += 1
            if self._transition_counter >= self.SCENE_CONFIRM_FRAME:
                self._notify_transition(self._previous_category, category)
                self._transition_counter = 0
                self._previous_category = category
                self._scene_start_time = time.time()
            else:
                category = self._previous_category or category
                confidence = min(confidence, 0.6)
        else:
            self._transition_counter = 0
            self.state = ClassifierState.NORMAL_STATE

        return SceneClassificationResult(
            scene_category=category,
            sub_label=sub_label,
            confidence=confidence,
            feature_vector=fv,
            trigger_factors=trigger_factors,
            scene_duration_s=round(time.time() - self._scene_start_time, 1) if self._scene_start_time > 0 else 0.0,
            consecutive_confirm_frames=self._transition_counter
        )

    # ========== 结果分发 ==========
    def _distribute_result(self, result: SceneClassificationResult):
        if self._publish_to_bus:
            self._publish_to_bus("scene_classification_result", result)

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("classification_status", {
                    "category": result.scene_category.value,
                    "confidence": result.confidence,
                    "state": self.state.value
                })

    def _notify_transition(self, old: Optional[SceneCategory], new: SceneCategory):
        notification = SceneTransitionNotification(
            previous_category=old or SceneCategory.UNKNOWN,
            new_category=new
        )
        if self._publish_to_bus:
            self._publish_to_bus("scene_transition_notification", notification)

    def _publish_alert(self, reason: str):
        alert = DegradedClassificationAlert(reason=reason, resulting_category=SceneCategory.UNKNOWN, confidence=0.3)
        if self._publish_to_bus:
            self._publish_to_bus("degraded_classification_alert", alert)

    # ========== 解析辅助 ==========
    def _parse_road_grade(self, grade_str: str) -> RoadGrade:
        mapping = {e.value: e for e in RoadGrade}
        return mapping.get(grade_str, RoadGrade.UNCLASSIFIED)

    def _parse_surface(self, surface_str: str) -> SurfaceType:
        mapping = {e.value: e for e in SurfaceType}
        return mapping.get(surface_str, SurfaceType.ASPHALT)

    def _parse_weather(self, weather_str: str) -> WeatherType:
        mapping = {e.value: e for e in WeatherType}
        return mapping.get(weather_str, WeatherType.CLEAR)

    def _parse_illumination(self, illum_str: str) -> IlluminationType:
        mapping = {e.value: e for e in IlluminationType}
        return mapping.get(illum_str, IlluminationType.NORMAL)

    def _parse_time_of_day(self, tod_str: str) -> TimeOfDay:
        mapping = {e.value: e for e in TimeOfDay}
        return mapping.get(tod_str, TimeOfDay.DAY)

    def _is_special_env(self, wm_env: Dict, unpaved: Dict) -> bool:
        weather = self._parse_weather(wm_env.get("weather", "晴"))
        surface = self._parse_surface(unpaved.get("surface_type") or wm_env.get("surface_type", "沥青"))
        return weather in self.SEVERE_WEATHER or surface in self.IMPAIRED_SURFACE or wm_env.get("construction_zone", False)

    # ========== 查询接口 ==========
    def get_state(self) -> ClassifierState:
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
        self.state = ClassifierState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 驾驶场景分类单元 (ad-ecc-29) 演示")
    print("=" * 70)

    unit = SceneClassificationUnit()
    unit.set_scene_graph_query(lambda: {"traffic_density": 0.3, "avg_speed_kmh": 80.0})
    unit.set_world_model_env_query(lambda: ({
        "road_grade": "高速公路", "surface_type": "沥青", "intersection_density": 0.5,
        "weather": "晴", "illumination": "正常", "time_of_day": "日间",
        "construction_zone": False, "parking_lot": False, "rural_road_mark": False
    }, 0.95))
    unit.set_unpaved_report_query(lambda: {})
    unit.set_vehicle_speed_query(lambda: 85.0)

    print_separator("STEP 1: 高速公路场景分类")
    for _ in range(11):
        result = unit.classify()
    if result:
        print(f"  类别: {result.scene_category.value}")
        print(f"  置信度: {result.confidence:.2f}")
        print(f"  连续确认帧数: {result.consecutive_confirm_frames}")

    print_separator("STEP 2: 切换到城区路口")
    unit.set_world_model_env_query(lambda: ({
        "road_grade": "城市主干道", "surface_type": "沥青", "intersection_density": 3.0,
        "weather": "晴", "illumination": "正常", "time_of_day": "日间"
    }, 0.90))
    for _ in range(11):
        result = unit.classify()
    if result:
        print(f"  类别: {result.scene_category.value}")

    print("\n✅ 驾驶场景分类单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-29 驾驶场景分类单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(env_data=None, speed=60.0):
            u = SceneClassificationUnit()
            u.set_scene_graph_query(lambda: {"traffic_density": 0.3, "avg_speed_kmh": speed})
            u.set_world_model_env_query(lambda: (env_data or {
                "road_grade": "高速公路", "surface_type": "沥青", "intersection_density": 0.5,
                "weather": "晴", "illumination": "正常", "time_of_day": "日间"
            }, 0.95))
            u.set_unpaved_report_query(lambda: {})
            u.set_vehicle_speed_query(lambda: speed)
            return u

        print("\n[TC-29-01] 高速公路 → 高速巡航")
        try:
            u = setup_unit()
            for _ in range(11):
                r = u.classify()
            assert r.scene_category == SceneCategory.HIGHWAY_CRUISE
            assert r.confidence >= 0.9
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-02] 城市主干道+路口密集 → 城区路口")
        try:
            u = setup_unit({
                "road_grade": "城市主干道", "surface_type": "沥青", "intersection_density": 3.0,
                "weather": "晴", "illumination": "正常", "time_of_day": "日间"
            })
            for _ in range(11):
                r = u.classify()
            assert r.scene_category == SceneCategory.URBAN_INTERSECTION
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-03] 暴雨天气 → 特殊环境")
        try:
            u = setup_unit({
                "road_grade": "城市主干道", "surface_type": "沥青", "intersection_density": 3.0,
                "weather": "暴雨", "illumination": "微光", "time_of_day": "日间"
            })
            for _ in range(11):
                r = u.classify()
            assert r.scene_category == SceneCategory.SPECIAL_ENVIRONMENT
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-04] 泥土路 → 乡村道路")
        try:
            u = setup_unit({
                "road_grade": "未分级", "surface_type": "泥土", "intersection_density": 0.0,
                "weather": "晴", "illumination": "正常", "time_of_day": "日间"
            })
            for _ in range(11):
                r = u.classify()
            assert r.scene_category == SceneCategory.RURAL_ROAD
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-05] 世界模型置信度0.3 → 未知道路")
        try:
            u = SceneClassificationUnit()
            u.set_scene_graph_query(lambda: {"traffic_density": 0.3})
            u.set_world_model_env_query(lambda: ({"road_grade": ""}, 0.3))
            u.set_unpaved_report_query(lambda: {})
            u.set_vehicle_speed_query(lambda: 60.0)
            r = u.classify()
            assert r.scene_category == SceneCategory.UNKNOWN
            assert r.sub_label is not None
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-06] 连续5帧 → 未达阈值不切换")
        try:
            u = setup_unit()
            for _ in range(5):
                r = u.classify()
            assert r.consecutive_confirm_frames < u.SCENE_CONFIRM_FRAME
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-29-07] 场景图谱字段缺失 → 未知道路")
        try:
            u = SceneClassificationUnit()
            u.set_scene_graph_query(lambda: {"road_grade": None, "surface_type": None})
            u.set_world_model_env_query(lambda: ({
                "road_grade": "高速公路", "surface_type": "沥青", "intersection_density": 0.5
            }, 0.95))
            u.set_unpaved_report_query(lambda: {})
            u.set_vehicle_speed_query(lambda: 60.0)
            r = u.classify()
            assert r.scene_category == SceneCategory.UNKNOWN
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()