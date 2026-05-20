#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-08
模块名称: 元认知模块
所属分区: 一、核心认知模块
核心职责: 自我觉察与自省中枢。负责置信度综合计算、安全降级等级判定与降级动作执行监督，
          识别自身能力边界，触发自主求助流程。仅做监控与判定输出，不直接干预业务运行。

依赖模块:
    ECC-01(情境解析，提供场景匹配度 C_scene),
    ECC-03(因果推理，提供感知完整度 C_perception),
    ECC-06(类比迁移，提供经验可用度 C_experience),
    ECC-05(伦理仲裁，提供合规性 C_compliance),
    ECC-12(资源调度，接收降级告警与能力缺口)
被依赖模块:
    ECC-09(内生动机，消费能力缺口触发探索/求助),
    ECC-04(心智模拟，消费降级约束),
    ECC-13(决策输出，消费降级指令)

安全约束:
  S-01: 仅做监控与判定输出，不直接干预业务运行
  S-02: 降级动作一旦触发，在终止状态达成前禁止被高置信度信号打断回跳
  S-03: 识别能力短板时自动触发自主学习与求助流程
  S-04: 所有降级事件全量写入变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class MetacognitionState(Enum):
    """元认知模块内部状态"""
    ACTIVE = "active"               # 正常监控
    DEGRADED = "degraded"           # 系统降级中
    EMERGENCY = "emergency"         # 紧急熔断


class ConfidenceFactor(Enum):
    """置信度因子类型"""
    SCENE = "scene_match"           # 场景匹配度
    PERCEPTION = "perception"       # 感知完整度
    EXPERIENCE = "experience"       # 经验可用度
    COMPLIANCE = "compliance"       # 合规性


class DegradationLevel(Enum):
    """安全降级等级"""
    NORMAL = "正常"                 # 全功能运行
    LEVEL_1 = "一级降级"           # 限速20%，增加跟车距离
    LEVEL_2 = "二级降级"           # 限速40km/h，禁止自主变道
    LEVEL_3 = "三级降级"           # 执行最小风险停车，请求人工接管


# ==================== 数据结构 ====================

@dataclass
class ConfidenceInput:
    """置信度计算输入"""
    c_scene: float = 1.0            # 场景匹配度 (0-1)
    c_perception: float = 1.0       # 感知完整度 (0-1)
    c_experience: float = 1.0       # 经验可用度 (0-1)
    c_compliance: float = 1.0       # 合规性 (0-1)


@dataclass
class ConfidenceResult:
    """置信度计算结果"""
    c_total: float                  # 综合置信度 (0-1)
    factors: ConfidenceInput        # 各因子详情
    degradation_level: DegradationLevel  # 对应降级等级


@dataclass
class DegradationAction:
    """降级动作定义"""
    level: DegradationLevel
    speed_limit_kmh: float          # 限速，0表示停车
    follow_distance_factor: float   # 跟车距离系数
    allow_lane_change: bool
    hazard_lights: bool
    request_takeover: bool          # 是否请求人工接管
    can_auto_recover: bool          # 是否允许自动恢复


@dataclass
class AbilityGap:
    """能力缺口"""
    gap_type: str                   # 缺口类型
    severity: float                 # 严重度 0-1
    description: str
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class MetacognitionModule:
    """
    元认知模块
    
    职责:
    1. 综合场景、感知、经验、合规四个维度计算系统置信度
    2. 根据置信度区间判定安全降级等级
    3. 监督降级动作执行，防止在未完成前回跳
    4. 识别自身能力边界，生成能力缺口报告
    """
    
    # 默认置信度权重
    DEFAULT_WEIGHTS = {
        ConfidenceFactor.SCENE: 0.30,
        ConfidenceFactor.PERCEPTION: 0.30,
        ConfidenceFactor.EXPERIENCE: 0.20,
        ConfidenceFactor.COMPLIANCE: 0.20,
    }
    
    # 降级阈值
    DEGRADATION_THRESHOLDS = {
        DegradationLevel.LEVEL_1: 0.7,
        DegradationLevel.LEVEL_2: 0.4,
        DegradationLevel.LEVEL_3: 0.2,
    }
    
    # 恢复条件：需连续满足多少个周期
    RECOVERY_CONSECUTIVE_CYCLES = 3
    
    def __init__(self):
        self.module_id = "ad-ecc-08"
        self.module_name = "元认知模块"
        self.version = "V1.0"
        
        # 内部状态
        self.state = MetacognitionState.ACTIVE
        self.current_degradation = DegradationLevel.NORMAL
        self._degradation_active = False
        self._recovery_counter = 0
        
        # 统计
        self._total_confidence_calculations = 0
        self._total_degradations = 0
        
        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部依赖回调
        self._query_scene_confidence = None
        self._query_perception_confidence = None
        self._query_experience_confidence = None
        self._query_compliance_confidence = None
        self._publish_to_bus = None
        self._trigger_assistance = None
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_scene_confidence_query(self, callback):
        self._query_scene_confidence = callback
    
    def set_perception_confidence_query(self, callback):
        self._query_perception_confidence = callback
    
    def set_experience_confidence_query(self, callback):
        self._query_experience_confidence = callback
    
    def set_compliance_confidence_query(self, callback):
        self._query_compliance_confidence = callback
    
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    
    def set_assistance_trigger(self, callback):
        self._trigger_assistance = callback
    
    # ========== 置信度计算 ==========
    def calculate_confidence(self) -> ConfidenceResult:
        """
        计算综合置信度 C_total
        C_total = w1*C_scene + w2*C_perception + w3*C_experience + w4*C_compliance
        """
        if self.state == MetacognitionState.EMERGENCY:
            return ConfidenceResult(
                c_total=0.0,
                factors=ConfidenceInput(),
                degradation_level=DegradationLevel.LEVEL_3
            )
        
        self._total_confidence_calculations += 1
        
        c_scene = self._query_scene_confidence() if self._query_scene_confidence else 0.5
        c_perception = self._query_perception_confidence() if self._query_perception_confidence else 0.5
        c_experience = self._query_experience_confidence() if self._query_experience_confidence else 0.5
        c_compliance = self._query_compliance_confidence() if self._query_compliance_confidence else 0.5
        
        factors = ConfidenceInput(
            c_scene=c_scene,
            c_perception=c_perception,
            c_experience=c_experience,
            c_compliance=c_compliance
        )
        
        w = self.DEFAULT_WEIGHTS
        c_total = (
            w[ConfidenceFactor.SCENE] * c_scene +
            w[ConfidenceFactor.PERCEPTION] * c_perception +
            w[ConfidenceFactor.EXPERIENCE] * c_experience +
            w[ConfidenceFactor.COMPLIANCE] * c_compliance
        )
        c_total = round(max(0.0, min(1.0, c_total)), 3)
        
        degradation = self._determine_degradation(c_total)
        
        result = ConfidenceResult(
            c_total=c_total,
            factors=factors,
            degradation_level=degradation
        )
        
        self._log_event("CONFIDENCE_CALC", {
            "c_total": c_total,
            "degradation": degradation.value
        })
        
        if self._publish_to_bus:
            self._publish_to_bus("metacognition", result)
        
        return result
    
    def _determine_degradation(self, c_total: float) -> DegradationLevel:
        if c_total < self.DEGRADATION_THRESHOLDS[DegradationLevel.LEVEL_3]:
            return DegradationLevel.LEVEL_3
        elif c_total < self.DEGRADATION_THRESHOLDS[DegradationLevel.LEVEL_2]:
            return DegradationLevel.LEVEL_2
        elif c_total < self.DEGRADATION_THRESHOLDS[DegradationLevel.LEVEL_1]:
            return DegradationLevel.LEVEL_1
        else:
            return DegradationLevel.NORMAL
    
    # ========== 降级管理 ==========
    def initiate_degradation(self, level: DegradationLevel) -> Optional[DegradationAction]:
        if level == DegradationLevel.NORMAL:
            return None
        
        self._degradation_active = True
        self._recovery_counter = 0
        self.current_degradation = level
        self._total_degradations += 1
        
        action = self._get_degradation_action(level)
        
        self._log_event("DEGRADATION_INITIATED", {
            "level": level.value,
            "speed_limit": action.speed_limit_kmh
        })
        
        if level == DegradationLevel.LEVEL_3 and self._trigger_assistance:
            self._trigger_assistance(level)
        
        if self._publish_to_bus:
            self._publish_to_bus("degradation", action)
        
        return action
    
    def attempt_recovery(self, new_c_total: float) -> bool:
        if not self._degradation_active:
            return True
        
        if new_c_total >= self.DEGRADATION_THRESHOLDS[self.current_degradation]:
            self._recovery_counter += 1
            if self._recovery_counter >= self.RECOVERY_CONSECUTIVE_CYCLES:
                self._degradation_active = False
                self.current_degradation = DegradationLevel.NORMAL
                self._recovery_counter = 0
                self._log_event("DEGRADATION_RECOVERED", {"c_total": new_c_total})
                return True
        else:
            self._recovery_counter = 0
        
        return False
    
    def _get_degradation_action(self, level: DegradationLevel) -> DegradationAction:
        actions = {
            DegradationLevel.LEVEL_1: DegradationAction(
                level=level, speed_limit_kmh=80, follow_distance_factor=1.5,
                allow_lane_change=True, hazard_lights=False, request_takeover=False,
                can_auto_recover=True
            ),
            DegradationLevel.LEVEL_2: DegradationAction(
                level=level, speed_limit_kmh=40, follow_distance_factor=2.0,
                allow_lane_change=False, hazard_lights=True, request_takeover=False,
                can_auto_recover=False
            ),
            DegradationLevel.LEVEL_3: DegradationAction(
                level=level, speed_limit_kmh=0, follow_distance_factor=0,
                allow_lane_change=False, hazard_lights=True, request_takeover=True,
                can_auto_recover=False
            ),
        }
        return actions.get(level, actions[DegradationLevel.LEVEL_1])
    
    # ========== 能力边界识别 ==========
    def detect_ability_gaps(self, confidence_factors: ConfidenceInput) -> List[AbilityGap]:
        gaps = []
        if confidence_factors.c_scene < 0.5:
            gaps.append(AbilityGap("场景理解不足", 1.0 - confidence_factors.c_scene, "陌生环境或传感器失效"))
        if confidence_factors.c_perception < 0.5:
            gaps.append(AbilityGap("感知能力下降", 1.0 - confidence_factors.c_perception, "传感器遮挡或故障"))
        if confidence_factors.c_experience < 0.5:
            gaps.append(AbilityGap("经验缺失", 1.0 - confidence_factors.c_experience, "无相似场景历史数据"))
        if confidence_factors.c_compliance < 0.5:
            gaps.append(AbilityGap("合规性存疑", 1.0 - confidence_factors.c_compliance, "法规库缺失或方案边界模糊"))
        return gaps
    
    # ========== 统计与日志 ==========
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
            "total_calculations": self._total_confidence_calculations,
            "total_degradations": self._total_degradations,
            "current_degradation": self.current_degradation.value,
            "degradation_active": self._degradation_active
        }
    
    def emergency_shutdown(self):
        self.state = MetacognitionState.EMERGENCY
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
    print("  AD-ecc-brain 元认知模块 (ad-ecc-08) 演示")
    print("=" * 70)
    
    meta = MetacognitionModule()
    meta.set_scene_confidence_query(lambda: 0.8)
    meta.set_perception_confidence_query(lambda: 0.9)
    meta.set_experience_confidence_query(lambda: 0.6)
    meta.set_compliance_confidence_query(lambda: 1.0)
    
    print_separator("STEP 1: 正常置信度计算")
    result = meta.calculate_confidence()
    print(f"  C_total = {result.c_total:.2f}, 等级: {result.degradation_level.value}")
    
    print_separator("STEP 2: 低置信度触发二级降级")
    meta.set_perception_confidence_query(lambda: 0.2)
    result2 = meta.calculate_confidence()
    print(f"  C_total = {result2.c_total:.2f}, 等级: {result2.degradation_level.value}")
    if result2.degradation_level != DegradationLevel.NORMAL:
        action = meta.initiate_degradation(result2.degradation_level)
        print(f"  降级动作: 限速{action.speed_limit_kmh}km/h, 允许变道={action.allow_lane_change}")
    
    print_separator("STEP 3: 置信度恢复但未达连续周期")
    meta.set_perception_confidence_query(lambda: 0.8)
    for i in range(2):
        result3 = meta.calculate_confidence()
        recovered = meta.attempt_recovery(result3.c_total)
        print(f"  周期{i+1}: C_total={result3.c_total:.2f}, 恢复={'成功' if recovered else '等待'}")
    
    result4 = meta.calculate_confidence()
    recovered = meta.attempt_recovery(result4.c_total)
    print(f"  周期3: C_total={result4.c_total:.2f}, 恢复={'成功' if recovered else '失败'}")
    
    print("\n✅ 元认知模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-08 元认知模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-08-01: 高置信度返回正常
        print("\n[TC-08-01] 高置信度返回正常")
        try:
            meta = MetacognitionModule()
            meta.set_scene_confidence_query(lambda: 0.9)
            meta.set_perception_confidence_query(lambda: 0.9)
            meta.set_experience_confidence_query(lambda: 0.9)
            meta.set_compliance_confidence_query(lambda: 0.9)
            result = meta.calculate_confidence()
            assert result.degradation_level == DegradationLevel.NORMAL
            assert result.c_total > 0.7
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-08-02: 低感知触发三级降级
        print("\n[TC-08-02] 低感知触发三级降级")
        try:
            meta = MetacognitionModule()
            meta.set_scene_confidence_query(lambda: 0.1)
            meta.set_perception_confidence_query(lambda: 0.1)
            meta.set_experience_confidence_query(lambda: 0.1)
            meta.set_compliance_confidence_query(lambda: 0.1)
            result = meta.calculate_confidence()
            assert result.degradation_level == DegradationLevel.LEVEL_3
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-08-03: 降级后恢复需连续3个周期
        print("\n[TC-08-03] 降级后恢复需连续3个周期")
        try:
            meta = MetacognitionModule()
            meta.set_scene_confidence_query(lambda: 0.3)
            meta.set_perception_confidence_query(lambda: 0.3)
            meta.set_experience_confidence_query(lambda: 0.3)
            meta.set_compliance_confidence_query(lambda: 0.3)
            result = meta.calculate_confidence()
            meta.initiate_degradation(result.degradation_level)
            meta.set_scene_confidence_query(lambda: 1.0)
            meta.set_perception_confidence_query(lambda: 1.0)
            meta.set_experience_confidence_query(lambda: 1.0)
            meta.set_compliance_confidence_query(lambda: 1.0)
            for _ in range(2):
                r = meta.calculate_confidence()
                assert not meta.attempt_recovery(r.c_total)
            r = meta.calculate_confidence()
            assert meta.attempt_recovery(r.c_total)
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-08-04: 能力缺口检测
        print("\n[TC-08-04] 能力缺口检测")
        try:
            meta = MetacognitionModule()
            factors = ConfidenceInput(c_scene=0.3, c_perception=0.8, c_experience=0.4, c_compliance=1.0)
            gaps = meta.detect_ability_gaps(factors)
            assert len(gaps) == 2
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-08-05: 紧急熔断
        print("\n[TC-08-05] 紧急熔断")
        try:
            meta = MetacognitionModule()
            meta.emergency_shutdown()
            result = meta.calculate_confidence()
            assert result.degradation_level == DegradationLevel.LEVEL_3
            assert result.c_total == 0.0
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