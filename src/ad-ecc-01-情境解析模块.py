#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-01
模块名称: 情境解析模块（全局感知入口，世界模型查询中枢）
所属分区: 一、核心认知模块
核心职责: 将多模态感知数据融合为结构化场景图谱，结合世界模型、交通法规、
          情绪意图数据，输出场景综合认知报告，为全认知链路提供统一环境基底。
          不参与决策与运动控制。

依赖模块:
    ad-44(独立世界模型库), ad-45(交通法律法规库), ad-46(情绪意图感知库),
    ECC-10(社会心智模块，提供情绪查询接口)
被依赖模块:
    ECC-02(目标管理), ECC-03(因果推理), ECC-07(工作记忆), ECC-12(全域调度),
    ECC-29(驾驶场景分类单元)

安全约束:
    S-01: 本模块不参与决策与运动控制，仅提供环境数据
    S-02: 故障触发感知降级，禁止直连运动接口，外部通信统一经 ECC-12 中转
    S-03: 传感器数据融合须通过冗余校验，单点失效不影响整体场景认知
    S-04: 感知失效冗余预案须在 50ms 内激活
    S-05: 所有输出均附带置信度，下游模块须根据置信度调整信任权重
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import hashlib
import random


# ==================== 枚举定义 ====================

class SensorType(Enum):
    """传感器类型"""
    CAMERA = "camera"
    RADAR = "radar"
    LIDAR = "lidar"
    ULTRASONIC = "ultrasonic"
    IMU = "imu"
    GPS = "gps"


class ObjectClass(Enum):
    """目标类别（与 ad-44 世界模型对齐）"""
    VEHICLE = "机动车"
    PEDESTRIAN = "行人"
    CYCLIST = "非机动车"
    STATIC_OBSTACLE = "静态障碍物"
    TRAFFIC_SIGNAL = "信号灯"
    TRAFFIC_SIGN = "交通标志"
    ROAD_MARKING = "标线"
    SPECIAL_VEHICLE = "特种车辆"
    ANIMAL = "动物"
    UNKNOWN = "未知"


class RiskLevel(Enum):
    """风险等级"""
    LOW = "低"
    MEDIUM = "中"
    HIGH = "高"
    CRITICAL = "极高"


class SceneCategory(Enum):
    """场景类别（与 ECC-29 对齐）"""
    HIGHWAY_CRUISE = "高速巡航"
    URBAN_INTERSECTION = "城区路口"
    PARKING_LOW_SPEED = "泊车低速"
    SPECIAL_ENVIRONMENT = "特殊环境"
    GENERAL_DRIVING = "通用驾驶"
    RURAL_ROAD = "乡村道路"
    UNKNOWN = "未知道路"


# ==================== 数据结构 ====================

@dataclass
class RawSensorFrame:
    """原始传感器帧"""
    sensor_type: SensorType
    timestamp: float
    data: Any  # 实际项目中为图像/点云等
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class FusedObject:
    """融合后的目标实体"""
    object_id: str
    class_type: ObjectClass
    position: Tuple[float, float, float]  # x,y,z 相对坐标(m)
    velocity: Tuple[float, float, float]  # vx,vy,vz (m/s)
    dimensions: Tuple[float, float, float]  # 长,宽,高 (m)
    confidence: float  # 0-1
    source_sensors: List[SensorType]  # 参与融合的传感器
    wm_risk: Optional[Dict[str, Any]] = None  # 世界模型风险向量
    emotion_state: Optional[Dict[str, Any]] = None  # 情绪状态


@dataclass
class SceneGraph:
    """场景图谱"""
    timestamp: float
    ego_speed: float
    ego_position: Tuple[float, float]
    objects: List[FusedObject]
    lane_info: Dict[str, Any]
    traffic_lights: List[Dict[str, Any]]
    traffic_signs: List[Dict[str, Any]]
    weather: str
    illumination: str
    road_condition: str


@dataclass
class SceneCognitionReport:
    """场景综合认知报告"""
    timestamp: float
    scene_category: SceneCategory
    risk_level: RiskLevel
    objects_of_interest: List[str]  # 需重点关注的目标ID
    recommended_action_hint: str    # 仅建议，非决策
    raw_scene_graph_hash: str
    confidence: float  # 整体置信度
    details: Dict[str, Any] = field(default_factory=dict)


# ==================== 主类定义 ====================

class SceneContextParser:
    """
    情境解析模块主类
    
    职责：
    1. 接收多模态原始数据，执行融合生成场景图谱
    2. 查询世界模型、法规库、情绪库，丰富目标属性
    3. 输出标准化场景认知报告，供下游推理、模拟、分类使用
    
    使用示例:
        parser = SceneContextParser()
        parser.set_world_model_query(wm_query_callback)
        parser.set_traffic_law_query(law_query_callback)
        parser.set_emotion_query(emotion_query_callback)
        parser.set_bus_publisher(bus_publish_callback)
        
        scene = parser.feed_sensor_frames(cam, radar, lidar, uss, imu, gps)
        report = parser.generate_cognition_report(scene)
    """

    def __init__(self):
        self.module_id = "ad-ecc-01"
        self.module_name = "情境解析模块"
        self.version = "V1.0"

        # 内部状态
        self.state = "NORMAL"  # NORMAL / DEGRADED / EMERGENCY
        self.sensor_health = {
            SensorType.CAMERA: True,
            SensorType.RADAR: True,
            SensorType.LIDAR: True,
            SensorType.ULTRASONIC: True,
            SensorType.IMU: True,
            SensorType.GPS: True,
        }
        self.last_report: Optional[SceneCognitionReport] = None
        self.fallback_mode = False

        # 外部回调注入（由总线适配层赋值）
        self._query_world_model = None      # Callable[[str], Dict] 根据目标ID返回世界模型数据
        self._query_traffic_law = None      # Callable[[str], List] 根据场景类型返回适用法规
        self._query_emotion = None          # Callable[[str], Dict] 根据目标ID返回情绪数据
        self._publish_to_bus = None         # Callable[[str, Any], None] 发布消息到 MemoryBus

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_world_model_query(self, callback):
        """注入世界模型查询接口"""
        self._query_world_model = callback

    def set_traffic_law_query(self, callback):
        """注入交通法规查询接口"""
        self._query_traffic_law = callback

    def set_emotion_query(self, callback):
        """注入情绪意图查询接口"""
        self._query_emotion = callback

    def set_bus_publisher(self, callback):
        """注入总线发布接口"""
        self._publish_to_bus = callback

    # ========== 传感器数据入口 ==========
    def feed_sensor_frames(self,
                           camera_frame: RawSensorFrame,
                           radar_frame: RawSensorFrame,
                           lidar_frame: RawSensorFrame,
                           ultrasonic_frame: RawSensorFrame,
                           imu_data: Dict[str, float],
                           gps_data: Dict[str, float]) -> SceneGraph:
        """
        接收多模态数据，执行融合生成场景图谱
        
        Args:
            camera_frame: 摄像头帧
            radar_frame: 毫米波雷达帧
            lidar_frame: 激光雷达帧
            ultrasonic_frame: 超声波帧
            imu_data: IMU数据 {"speed": float, "accel_x": float, ...}
            gps_data: GPS数据 {"lat": float, "lon": float, "alt": float}
            
        Returns:
            SceneGraph 结构化场景图谱
        """
        if self.state == "EMERGENCY":
            return None

        # 多模态融合（实际项目使用卡尔曼滤波及匈牙利匹配）
        fused_objects = self._multimodal_fusion(
            camera_frame, radar_frame, lidar_frame, ultrasonic_frame)

        # 环境特征提取
        lane_info = self._extract_lane_info(camera_frame, lidar_frame)
        traffic_lights = self._detect_traffic_lights(camera_frame)
        traffic_signs = self._detect_traffic_signs(camera_frame)

        # 天气、光照、路面估计
        weather = self._estimate_weather(camera_frame)
        illumination = self._estimate_illumination(camera_frame)
        road_condition = self._estimate_road_condition(camera_frame, imu_data)

        scene = SceneGraph(
            timestamp=time.time(),
            ego_speed=imu_data.get("speed", 0.0),
            ego_position=(gps_data.get("lat", 0.0), gps_data.get("lon", 0.0)),
            objects=fused_objects,
            lane_info=lane_info,
            traffic_lights=traffic_lights,
            traffic_signs=traffic_signs,
            weather=weather,
            illumination=illumination,
            road_condition=road_condition,
        )
        return scene

    def generate_cognition_report(self, scene: SceneGraph) -> SceneCognitionReport:
        """
        基于场景图谱融合世界模型/法规/情绪，生成综合认知报告
        
        Args:
            scene: 场景图谱
            
        Returns:
            SceneCognitionReport 综合认知报告
        """
        # 1. 查询世界模型丰富物体属性
        enriched = []
        for obj in scene.objects:
            wm_info = {}
            if self._query_world_model:
                wm_info = self._query_world_model(obj.object_id) or {}
            obj.wm_risk = wm_info.get("risk_vector", {})
            # 查询情绪（仅对行人和非机动车）
            if obj.class_type in [ObjectClass.PEDESTRIAN, ObjectClass.CYCLIST] and self._query_emotion:
                obj.emotion_state = self._query_emotion(obj.object_id) or {}
            enriched.append(obj)

        # 2. 初步场景分类（实际由 ECC-29 细化，这里给出粗分类）
        scene_cat = self._rough_scene_classify(scene, enriched)

        # 3. 风险评估
        risk = self._assess_risk(enriched)

        # 4. 法规查询（异步友好，这里同步调用）
        applicable_rules = []
        if self._query_traffic_law:
            applicable_rules = self._query_traffic_law(scene_cat.value) or []

        # 5. 重点关注对象（风险评分 > 0.6 的目标）
        objects_of_interest = [
            obj.object_id for obj in enriched
            if obj.wm_risk.get("composite_score", 0.0) > 0.6
        ]

        # 6. 生成推荐动作提示（仅建议，不参与决策）
        action_hint = self._derive_action_hint(risk, scene_cat, objects_of_interest)

        # 7. 计算整体置信度
        confidence = self._compute_confidence()

        report = SceneCognitionReport(
            timestamp=time.time(),
            scene_category=scene_cat,
            risk_level=risk,
            objects_of_interest=objects_of_interest,
            recommended_action_hint=action_hint,
            raw_scene_graph_hash=self._hash_scene(scene),
            confidence=confidence,
            details={
                "rules_count": len(applicable_rules),
                "objects_count": len(scene.objects),
                "weather": scene.weather,
                "road_condition": scene.road_condition,
            }
        )

        self.last_report = report

        # 发布到 MemoryBus
        if self._publish_to_bus:
            self._publish_to_bus("scene_cognition", report)

        return report

    # ========== 感知失效冗余预案 (S-04) ==========
    def activate_sensor_fallback(self, failed_sensors: List[SensorType]):
        """
        传感器失效时激活备用策略
        
        Args:
            failed_sensors: 故障传感器列表
        """
        for s in failed_sensors:
            self.sensor_health[s] = False
        self.fallback_mode = True
        if SensorType.CAMERA in failed_sensors:
            print(f"[{self.module_id}] 摄像头失效，切换至雷达主导感知")
        if SensorType.LIDAR in failed_sensors:
            print(f"[{self.module_id}] 激光雷达失效，提高视觉与毫米波权重")
        self.state = "DEGRADED"

    # ========== 内部逻辑 ==========
    def _multimodal_fusion(self, camera_frame, radar_frame,
                           lidar_frame, ultrasonic_frame) -> List[FusedObject]:
        """
        多模态数据融合
        
        实际项目实现：
        - 目标检测（各传感器独立推理）
        - 时间同步与坐标变换
        - 卡尔曼滤波运动模型
        - 匈牙利算法数据关联
        - 多传感器加权融合
        
        此处返回模拟数据供演示。
        """
        if camera_frame is None:
            return []
        # 模拟生成一些融合目标（实际应从传感器推理结果构建）
        objects = [
            FusedObject(
                object_id=f"obj-{i:03d}",
                class_type=random.choice([ObjectClass.VEHICLE, ObjectClass.PEDESTRIAN]),
                position=(random.uniform(-50, 100), random.uniform(-10, 10), 0.0),
                velocity=(random.uniform(-30, 30), random.uniform(-5, 5), 0.0),
                dimensions=(4.5, 1.8, 1.5),
                confidence=random.uniform(0.7, 1.0),
                source_sensors=[SensorType.CAMERA, SensorType.RADAR],
            )
            for i in range(random.randint(3, 8))
        ]
        return objects

    def _extract_lane_info(self, camera_frame, lidar_frame) -> Dict[str, Any]:
        return {
            "current_lane": 1,
            "total_lanes": 2,
            "lane_type": "dashed",
            "lane_width": 3.5,
        }

    def _detect_traffic_lights(self, camera_frame) -> List[Dict[str, Any]]:
        return [
            {"id": "TL01", "state": "GREEN", "confidence": 0.98},
        ]

    def _detect_traffic_signs(self, camera_frame) -> List[Dict[str, Any]]:
        return [
            {"id": "TS01", "type": "限速", "value": 60, "confidence": 0.95},
        ]

    def _estimate_weather(self, camera_frame) -> str:
        return "CLEAR"

    def _estimate_illumination(self, camera_frame) -> str:
        return "DAYLIGHT"

    def _estimate_road_condition(self, camera_frame, imu_data) -> str:
        return "DRY"

    def _rough_scene_classify(self, scene: SceneGraph,
                              objects: List[FusedObject]) -> SceneCategory:
        """粗粒度场景分类，供报告使用"""
        if scene.ego_speed > 80:
            return SceneCategory.HIGHWAY_CRUISE
        if any(obj.class_type == ObjectClass.PEDESTRIAN for obj in objects):
            return SceneCategory.URBAN_INTERSECTION
        return SceneCategory.GENERAL_DRIVING

    def _assess_risk(self, objects: List[FusedObject]) -> RiskLevel:
        """基于世界模型风险向量评估整体风险"""
        max_score = 0.0
        for obj in objects:
            score = obj.wm_risk.get("composite_score", 0.0) if obj.wm_risk else 0.0
            if score > max_score:
                max_score = score
        if max_score > 0.9: return RiskLevel.CRITICAL
        if max_score > 0.7: return RiskLevel.HIGH
        if max_score > 0.4: return RiskLevel.MEDIUM
        return RiskLevel.LOW

    def _derive_action_hint(self, risk: RiskLevel, scene: SceneCategory,
                            important_ids: List[str]) -> str:
        if risk == RiskLevel.CRITICAL:
            return "紧急：立即减速或避让"
        if risk == RiskLevel.HIGH:
            return "高警惕：持续监控关键目标"
        return "保持正常驾驶"

    def _compute_confidence(self) -> float:
        healthy = sum(1 for v in self.sensor_health.values() if v)
        return min(healthy / len(self.sensor_health), 1.0)

    def _hash_scene(self, scene: SceneGraph) -> str:
        raw = f"{scene.ego_position}{scene.ego_speed}{len(scene.objects)}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    # ========== 异常处理 ==========
    def emergency_shutdown(self):
        self.state = "EMERGENCY"
        print(f"[{self.module_id}] 紧急熔断，停止感知输出")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 情境解析模块 (ad-ecc-01) 演示")
    print("=" * 70)

    # 1. 初始化模块
    parser = SceneContextParser()

    # 2. 注入模拟外部依赖
    def mock_wm_query(obj_id):
        return {"risk_vector": {"composite_score": random.uniform(0.1, 0.9)}}

    def mock_law_query(scene_type):
        return ["限速60km/h", "红灯停车"]

    def mock_emotion_query(obj_id):
        return {"emotion": "平静", "attention": "集中"}

    parser.set_world_model_query(mock_wm_query)
    parser.set_traffic_law_query(mock_law_query)
    parser.set_emotion_query(mock_emotion_query)

    # 3. 模拟多模态数据
    cam = RawSensorFrame(SensorType.CAMERA, time.time(), None)
    radar = RawSensorFrame(SensorType.RADAR, time.time(), None)
    lidar = RawSensorFrame(SensorType.LIDAR, time.time(), None)
    uss = RawSensorFrame(SensorType.ULTRASONIC, time.time(), None)
    imu = {"speed": 65.0}
    gps = {"lat": 31.2304, "lon": 121.4737}

    # 4. 生成场景图谱
    print_separator("STEP 1: 生成场景图谱")
    scene = parser.feed_sensor_frames(cam, radar, lidar, uss, imu, gps)
    if scene:
        print(f"  车速: {scene.ego_speed} km/h")
        print(f"  融合目标数: {len(scene.objects)}")
        print(f"  天气: {scene.weather}, 光照: {scene.illumination}")

    # 5. 生成认知报告
    print_separator("STEP 2: 生成场景认知报告")
    report = parser.generate_cognition_report(scene)
    print(f"  场景类别: {report.scene_category.value}")
    print(f"  风险等级: {report.risk_level.value}")
    print(f"  置信度: {report.confidence:.2f}")
    print(f"  重点关注对象: {report.objects_of_interest}")
    print(f"  推荐动作: {report.recommended_action_hint}")

    # 6. 模拟传感器降级
    print_separator("STEP 3: 传感器降级测试")
    parser.activate_sensor_fallback([SensorType.LIDAR])
    report2 = parser.generate_cognition_report(scene)
    print(f"  降级后置信度: {report2.confidence:.2f}")

    print("\n✅ 情境解析模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-01 情境解析模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        # TC-01-01: 基本场景图谱生成
        print("\n[TC-01-01] 场景图谱生成")
        try:
            parser = SceneContextParser()
            cam = RawSensorFrame(SensorType.CAMERA, time.time(), None)
            radar = RawSensorFrame(SensorType.RADAR, time.time(), None)
            lidar = RawSensorFrame(SensorType.LIDAR, time.time(), None)
            uss = RawSensorFrame(SensorType.ULTRASONIC, time.time(), None)
            imu = {"speed": 80.0}
            gps = {"lat": 39.9, "lon": 116.4}
            scene = parser.feed_sensor_frames(cam, radar, lidar, uss, imu, gps)
            assert scene is not None
            assert scene.ego_speed == 80.0
            assert len(scene.objects) >= 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-01-02: 认知报告输出且结构完整
        print("\n[TC-01-02] 认知报告结构完整性")
        try:
            parser = SceneContextParser()
            parser.set_world_model_query(lambda oid: {"risk_vector": {"composite_score": 0.5}})
            cam = RawSensorFrame(SensorType.CAMERA, time.time(), None)
            scene = parser.feed_sensor_frames(cam, None, None, None, {"speed": 30}, {"lat": 0, "lon": 0})
            report = parser.generate_cognition_report(scene)
            assert report.scene_category is not None
            assert report.risk_level is not None
            assert report.confidence > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-01-03: 传感器降级后置信度下降
        print("\n[TC-01-03] 传感器降级后置信度下降")
        try:
            parser = SceneContextParser()
            parser.activate_sensor_fallback([SensorType.CAMERA, SensorType.RADAR])
            cam = RawSensorFrame(SensorType.CAMERA, time.time(), None)
            scene = parser.feed_sensor_frames(cam, None, None, None, {"speed": 0}, {"lat": 0, "lon": 0})
            report = parser.generate_cognition_report(scene)
            assert report.confidence < 1.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-01-04: 紧急熔断后不再生成报告
        print("\n[TC-01-04] 紧急熔断后停止生成报告")
        try:
            parser = SceneContextParser()
            parser.emergency_shutdown()
            cam = RawSensorFrame(SensorType.CAMERA, time.time(), None)
            scene = parser.feed_sensor_frames(cam, None, None, None, {"speed": 0}, {"lat": 0, "lon": 0})
            assert scene is None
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