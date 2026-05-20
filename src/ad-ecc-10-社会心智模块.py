#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-10
模块名称: 社会心智模块
所属分区: 一、核心认知模块
核心职责: 道路参与者情绪意图感知的ECC侧唯一对接接口。向ad-46情绪意图感知库发起查询，
          接收并缓存所有路上可见人员的实时情绪状态与行为意图推断结果，为因果推理与
          伦理仲裁提供人际动态信息。仅提供决策辅助参考，不作为安全关键决策的唯一依据。

依赖模块:
    ad-46(道路参与者情绪意图感知库), ECC-01(情境解析，目标列表同步)
被依赖模块:
    ECC-03(因果推理), ECC-05(伦理仲裁)

安全约束:
  S-01: 情绪意图数据仅作为决策辅助参考，不可作为安全关键决策的唯一依据
  S-02: 安全关键决策须以世界模型TTC、目标类别、法规约束为核心判定条件
  S-03: 本模块不直接对接外部感知硬件，所有情绪原始数据由ad-46处理
  S-04: 行人/非机动车情绪查询结果不得包含任何可用于身份识别的生物特征数据
  S-05: 情绪数据缓存在内存中保留最长10秒，不落盘持久化存储
  S-06: 降级模式下须明确标记数据来源为"保守推断"
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class EmotionType(Enum):
    CALM = "平静"
    ANXIOUS = "焦躁"
    ANGRY = "暴怒"
    DISTRACTED = "分心"
    HESITANT = "犹豫"
    RUSHING = "匆忙"
    FEARFUL = "恐惧"
    CONFIDENT = "从容"
    UNKNOWN = "未知"


class AttentionLevel(Enum):
    FOCUSED = "集中"
    SCATTERED = "涣散"
    MODERATE = "一般"
    UNKNOWN = "未知"


class BehaviorIntent(Enum):
    WILL_YIELD = "可能让行"
    WILL_CROSS = "可能横穿"
    WILL_WAIT = "可能等待"
    WILL_RUSH = "可能抢行"
    WILL_BRAKE = "可能制动"
    WILL_ACCELERATE = "可能加速"
    UNCERTAIN = "不确定"


class ParticipantType(Enum):
    PEDESTRIAN = "行人"
    CYCLIST = "骑行者"
    E_BIKE_RIDER = "电动车骑行者"
    MOTORCYCLE_RIDER = "摩托车骑行者"
    DRIVER = "机动车驾驶员"
    ELDERLY = "老年人"
    CHILD = "儿童"
    DELIVERY_WORKER = "外卖/快递骑手"


class SocialMindState(Enum):
    NORMAL = "normal"
    DEGRADED = "degraded"
    PAUSED = "paused"


# ==================== 数据结构 ====================

@dataclass
class EmotionRecognition:
    target_id: str
    emotion: EmotionType = EmotionType.UNKNOWN
    confidence: float = 0.5
    attention: AttentionLevel = AttentionLevel.UNKNOWN
    intensity: float = 0.5
    is_disguised: bool = False


@dataclass
class IntentInference:
    target_id: str
    intent: BehaviorIntent = BehaviorIntent.UNCERTAIN
    confidence: float = 0.5
    contributing_factors: List[str] = field(default_factory=list)


@dataclass
class TrafficEmotionReport:
    target_id: str
    participant_type: ParticipantType = ParticipantType.PEDESTRIAN
    emotion: Optional[EmotionRecognition] = None
    intent: Optional[IntentInference] = None
    risk_elevated: bool = False
    risk_detail: str = ""
    is_degraded: bool = False
    is_stale: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class CacheEntry:
    report: TrafficEmotionReport
    access_count: int = 0
    last_access: float = field(default_factory=time.time)


@dataclass
class SocialMindReport:
    state: SocialMindState
    active_targets: int
    recent_query_count: int
    avg_confidence: float
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class SocialMindModule:
    
    CACHE_TTL_SEC = 2.0
    CACHE_CLEANUP_INTERVAL = 10.0
    MAX_CACHE_ENTRIES = 200
    MAX_QUERIES_PER_SEC_PER_TARGET = 10
    REPORT_INTERVAL_SEC = 5.0
    
    HIGH_RISK_EMOTIONS = {
        EmotionType.ANGRY, EmotionType.RUSHING, EmotionType.DISTRACTED,
        EmotionType.FEARFUL, EmotionType.ANXIOUS
    }
    HIGH_RISK_PARTICIPANTS = {
        ParticipantType.ELDERLY, ParticipantType.CHILD, ParticipantType.DELIVERY_WORKER
    }
    
    _CONSERVATIVE_EMOTION = {
        ParticipantType.DRIVER: EmotionType.CALM,
        ParticipantType.MOTORCYCLE_RIDER: EmotionType.CONFIDENT,
        ParticipantType.E_BIKE_RIDER: EmotionType.CONFIDENT,
        ParticipantType.CYCLIST: EmotionType.CALM,
        ParticipantType.PEDESTRIAN: EmotionType.UNKNOWN,
    }
    _CONSERVATIVE_INTENT = {
        ParticipantType.DRIVER: BehaviorIntent.WILL_BRAKE,
        ParticipantType.MOTORCYCLE_RIDER: BehaviorIntent.WILL_ACCELERATE,
        ParticipantType.E_BIKE_RIDER: BehaviorIntent.WILL_ACCELERATE,
        ParticipantType.CYCLIST: BehaviorIntent.WILL_YIELD,
        ParticipantType.PEDESTRIAN: BehaviorIntent.UNCERTAIN,
    }
    
    def __init__(self):
        self.module_id = "ad-ecc-10"
        self.module_name = "社会心智模块"
        self.version = "V1.0"
        
        self.state = SocialMindState.NORMAL
        self._cache: Dict[str, CacheEntry] = {}
        self._query_timestamps: Dict[str, List[float]] = {}
        self._last_cleanup = 0.0
        self._last_report = 0.0
        self._recent_query_count = 0
        
        self._total_queries = 0
        self._total_risk_elevations = 0
        
        self._pending_logs: List[Dict[str, Any]] = []
        
        self._query_emotion_lib = None
        self._publish_to_bus = None
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_emotion_lib_query(self, callback):
        self._query_emotion_lib = callback
    
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    
    # ========== 降级管理 ==========
    def notify_degraded(self):
        self.state = SocialMindState.DEGRADED
        self._log_event("DEGRADED", {"reason": "ad-46不可用或置信度过低"})
    
    def notify_recovered(self):
        self.state = SocialMindState.NORMAL
        self._log_event("RECOVERED", {})
    
    # ========== 查询接口 ==========
    def query_participant(self, target_id: str,
                          participant_type: ParticipantType,
                          features: Optional[Dict[str, Any]] = None) -> TrafficEmotionReport:
        if self.state == SocialMindState.PAUSED:
            return TrafficEmotionReport(target_id=target_id)
        
        self._total_queries += 1
        self._recent_query_count += 1
        
        # 高频限流
        if self._is_rate_limited(target_id):
            cached = self._cache.get(target_id)
            if cached:
                cached.access_count += 1
                cached.last_access = time.time()
                return cached.report
            return TrafficEmotionReport(target_id=target_id)
        
        # 缓存命中检查
        now = time.time()
        cached_entry = self._cache.get(target_id)
        if cached_entry and (now - cached_entry.report.timestamp) < self.CACHE_TTL_SEC:
            cached_entry.access_count += 1
            cached_entry.last_access = now
            return cached_entry.report
        
        # 生成报告
        report = self._generate_report(target_id, participant_type, features)
        
        # 缓存
        if len(self._cache) >= self.MAX_CACHE_ENTRIES:
            self._evict_one()
        self._cache[target_id] = CacheEntry(report=report, access_count=1, last_access=now)
        
        # 周期性任务
        self._periodic_cleanup()
        self._periodic_report()
        
        return report
    
    # ========== 内部生成逻辑 ==========
    def _generate_report(self, target_id: str, participant_type: ParticipantType,
                         features: Optional[Dict[str, Any]]) -> TrafficEmotionReport:
        if self.state == SocialMindState.DEGRADED:
            return self._conservative_report(target_id, participant_type)
        
        # 尝试从外挂库获取原始情绪数据
        emotion = self._recognize_emotion(target_id, participant_type, features)
        intent = self._infer_intent(target_id, participant_type, emotion, features)
        report = self._assess_risk(target_id, participant_type, emotion, intent)
        return report
    
    def _recognize_emotion(self, target_id: str, participant_type: ParticipantType,
                           features: Optional[Dict[str, Any]]) -> EmotionRecognition:
        facial = "未知"
        facial_conf = 0.5
        posture = "未知"
        posture_conf = 0.5
        
        if self._query_emotion_lib:
            lib_data = self._query_emotion_lib(target_id) or {}
            facial = lib_data.get("facial", "未知")
            facial_conf = lib_data.get("facial_conf", 0.5)
            posture = lib_data.get("posture", "未知")
            posture_conf = lib_data.get("posture_conf", 0.5)
        
        try:
            face_e = EmotionType(facial)
        except ValueError:
            face_e = EmotionType.UNKNOWN
        try:
            posture_e = EmotionType(posture)
        except ValueError:
            posture_e = EmotionType.UNKNOWN
        
        # 融合
        if face_e == posture_e and face_e != EmotionType.UNKNOWN:
            fused = face_e
            fused_conf = min(1.0, facial_conf * 0.6 + posture_conf * 0.4 + 0.1)
            disguised = False
        elif face_e != EmotionType.UNKNOWN and posture_e != EmotionType.UNKNOWN and face_e != posture_e:
            fused = face_e
            fused_conf = facial_conf * 0.7
            disguised = True
        elif face_e != EmotionType.UNKNOWN:
            fused = face_e
            fused_conf = facial_conf * 0.8
            disguised = False
        elif posture_e != EmotionType.UNKNOWN:
            fused = posture_e
            fused_conf = posture_conf * 0.7
            disguised = False
        else:
            fused = EmotionType.UNKNOWN
            fused_conf = 0.3
            disguised = False
        
        if fused in [EmotionType.DISTRACTED, EmotionType.HESITANT]:
            attention = AttentionLevel.SCATTERED
        elif fused in [EmotionType.CALM, EmotionType.CONFIDENT]:
            attention = AttentionLevel.FOCUSED
        else:
            attention = AttentionLevel.MODERATE
        
        intensity = min(1.0, fused_conf * (1.2 if disguised else 1.0))
        
        return EmotionRecognition(
            target_id=target_id,
            emotion=fused,
            confidence=round(fused_conf, 3),
            attention=attention,
            intensity=round(intensity, 3),
            is_disguised=disguised
        )
    
    def _infer_intent(self, target_id: str, participant_type: ParticipantType,
                      emotion: EmotionRecognition,
                      features: Optional[Dict[str, Any]]) -> IntentInference:
        factors = []
        is_waiting = features.get("at_crosswalk", False) if features else False
        is_looking = features.get("looking_at_ego", False) if features else False
        is_moving = features.get("moving_toward_road", False) if features else False
        
        if is_waiting and is_looking:
            intent = BehaviorIntent.WILL_WAIT
            conf = 0.8
            factors.append("在人行横道注视车辆")
        elif is_moving:
            if emotion.emotion == EmotionType.RUSHING:
                intent = BehaviorIntent.WILL_RUSH
                conf = 0.75
                factors.append("匆忙冲向道路")
            else:
                intent = BehaviorIntent.WILL_CROSS
                conf = 0.6
                factors.append("正向道路移动")
        elif emotion.emotion == EmotionType.ANGRY:
            intent = BehaviorIntent.WILL_RUSH
            conf = 0.7
            factors.append("情绪暴怒，可能冲动行为")
        elif emotion.attention == AttentionLevel.SCATTERED:
            intent = BehaviorIntent.UNCERTAIN
            conf = 0.4
            factors.append("注意力涣散，行为不可预测")
        elif emotion.emotion == EmotionType.CALM and is_looking:
            intent = BehaviorIntent.WILL_YIELD
            conf = 0.65
            factors.append("平静注视车辆，可能让行")
        else:
            intent = BehaviorIntent.UNCERTAIN
            conf = 0.35
        
        return IntentInference(
            target_id=target_id,
            intent=intent,
            confidence=round(conf, 3),
            contributing_factors=factors
        )
    
    def _assess_risk(self, target_id: str, participant_type: ParticipantType,
                     emotion: EmotionRecognition, intent: IntentInference) -> TrafficEmotionReport:
        risk = False
        details = []
        if emotion.emotion in self.HIGH_RISK_EMOTIONS:
            risk = True
            details.append(f"高风险情绪:{emotion.emotion.value}")
        if participant_type in self.HIGH_RISK_PARTICIPANTS:
            risk = True
            details.append(f"高风险群体:{participant_type.value}")
        if intent.intent in [BehaviorIntent.WILL_RUSH, BehaviorIntent.WILL_CROSS]:
            risk = True
            details.append(f"危险意图:{intent.intent.value}")
        if emotion.attention == AttentionLevel.SCATTERED:
            risk = True
            details.append("注意力涣散")
        if emotion.is_disguised:
            risk = True
            details.append("情绪掩饰")
        
        if risk:
            self._total_risk_elevations += 1
        
        report = TrafficEmotionReport(
            target_id=target_id,
            participant_type=participant_type,
            emotion=emotion,
            intent=intent,
            risk_elevated=risk,
            risk_detail="; ".join(details),
            is_degraded=self.state == SocialMindState.DEGRADED
        )
        if self._publish_to_bus:
            self._publish_to_bus("traffic_emotion", report)
        return report
    
    def _conservative_report(self, target_id: str, participant_type: ParticipantType) -> TrafficEmotionReport:
        emotion = EmotionRecognition(
            target_id=target_id,
            emotion=self._CONSERVATIVE_EMOTION.get(participant_type, EmotionType.UNKNOWN),
            confidence=0.3,
            attention=AttentionLevel.UNKNOWN,
            intensity=0.3
        )
        intent = IntentInference(
            target_id=target_id,
            intent=self._CONSERVATIVE_INTENT.get(participant_type, BehaviorIntent.UNCERTAIN),
            confidence=0.3
        )
        return TrafficEmotionReport(
            target_id=target_id,
            participant_type=participant_type,
            emotion=emotion,
            intent=intent,
            risk_elevated=False,
            is_degraded=True
        )
    
    # ========== 缓存与限流 ==========
    def _is_rate_limited(self, target_id: str) -> bool:
        now = time.time()
        if target_id not in self._query_timestamps:
            self._query_timestamps[target_id] = []
        timestamps = [t for t in self._query_timestamps[target_id] if now - t < 1.0]
        self._query_timestamps[target_id] = timestamps
        if len(timestamps) >= self.MAX_QUERIES_PER_SEC_PER_TARGET:
            return True
        timestamps.append(now)
        return False
    
    def _evict_one(self):
        if not self._cache:
            return
        key = min(self._cache.keys(), key=lambda k: (self._cache[k].access_count, self._cache[k].last_access))
        del self._cache[key]
    
    def _periodic_cleanup(self):
        now = time.time()
        if now - self._last_cleanup < self.CACHE_CLEANUP_INTERVAL:
            return
        self._last_cleanup = now
        expired = [tid for tid, entry in self._cache.items() if now - entry.last_access > self.CACHE_CLEANUP_INTERVAL]
        for tid in expired:
            del self._cache[tid]
    
    def _periodic_report(self):
        now = time.time()
        if now - self._last_report < self.REPORT_INTERVAL_SEC:
            return
        self._last_report = now
        confs = []
        for entry in self._cache.values():
            if entry.report.emotion:
                confs.append(entry.report.emotion.confidence)
        avg = sum(confs) / len(confs) if confs else 0.0
        report = SocialMindReport(
            state=self.state,
            active_targets=len(self._cache),
            recent_query_count=self._recent_query_count,
            avg_confidence=round(avg, 3)
        )
        self._recent_query_count = 0
        if self._publish_to_bus:
            self._publish_to_bus("social_mind_report", report)
    
    # ========== 日志 ==========
    def _log_event(self, event_type: str, details: Dict[str, Any]) -> None:
        safe_details = {k: v for k, v in details.items() if k not in ["raw_face", "raw_voice"]}
        self._pending_logs.append({
            "log_id": f"log-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "source_module": self.module_id,
            "details": safe_details,
            "timestamp": time.time()
        })
    
    def collect_pending_logs(self) -> List[Dict[str, Any]]:
        logs = self._pending_logs.copy()
        self._pending_logs.clear()
        return logs
    
    def get_statistics(self) -> Dict[str, Any]:
        return {
            "state": self.state.value,
            "cache_size": len(self._cache),
            "recent_query_count": self._recent_query_count,
            "total_queries": self._total_queries,
            "total_risk_elevations": self._total_risk_elevations
        }
    
    def emergency_shutdown(self):
        self.state = SocialMindState.PAUSED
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
    print("  AD-ecc-brain 社会心智模块 (ad-ecc-10) 演示")
    print("=" * 70)
    
    sm = SocialMindModule()
    
    # 模拟外挂库返回
    def mock_lib(tid):
        if tid == "ped-001":
            return {"facial": "焦躁", "facial_conf": 0.9, "posture": "匆忙", "posture_conf": 0.85}
        return {}
    sm.set_emotion_lib_query(mock_lib)
    
    print_separator("STEP 1: 完整查询（行人，有风险）")
    report = sm.query_participant("ped-001", ParticipantType.PEDESTRIAN, {"moving_toward_road": True})
    print(f"  情绪: {report.emotion.emotion.value}, 置信度: {report.emotion.confidence:.2f}")
    print(f"  意图: {report.intent.intent.value}, 风险升级: {report.risk_elevated}")
    
    print_separator("STEP 2: 缓存命中")
    report2 = sm.query_participant("ped-001", ParticipantType.PEDESTRIAN, {})
    print(f"  直接从缓存返回，情绪: {report2.emotion.emotion.value}")
    
    print_separator("STEP 3: 降级模式")
    sm.notify_degraded()
    report3 = sm.query_participant("driver-01", ParticipantType.DRIVER, {})
    print(f"  降级推断: 情绪={report3.emotion.emotion.value}, 意图={report3.intent.intent.value}, is_degraded={report3.is_degraded}")
    
    print(f"\n  统计: {sm.get_statistics()}")
    print("\n✅ 社会心智模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-10 社会心智模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-10-01: 正常查询与缓存
        print("\n[TC-10-01] 正常查询与缓存")
        try:
            sm = SocialMindModule()
            sm.set_emotion_lib_query(lambda tid: {"facial": "焦躁", "facial_conf": 0.9, "posture": "焦躁", "posture_conf": 0.85})
            report = sm.query_participant("p1", ParticipantType.PEDESTRIAN, {"moving_toward_road": True})
            assert report.emotion.emotion == EmotionType.ANXIOUS
            assert report.intent.intent == BehaviorIntent.WILL_RUSH
            assert report.risk_elevated
            # 二次查询应命中缓存
            report2 = sm.query_participant("p1", ParticipantType.PEDESTRIAN, {})
            assert report2.emotion.emotion == EmotionType.ANXIOUS
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-10-02: 情绪掩饰检测
        print("\n[TC-10-02] 情绪掩饰检测")
        try:
            sm = SocialMindModule()
            sm.set_emotion_lib_query(lambda tid: {"facial": "平静", "facial_conf": 0.7, "posture": "暴怒", "posture_conf": 0.9})
            report = sm.query_participant("p2", ParticipantType.PEDESTRIAN, {})
            assert report.emotion.is_disguised
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-10-03: 降级保守推断
        print("\n[TC-10-03] 降级保守推断")
        try:
            sm = SocialMindModule()
            sm.notify_degraded()
            report = sm.query_participant("driver-01", ParticipantType.DRIVER, {})
            assert report.is_degraded
            assert report.emotion.emotion == EmotionType.CALM
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-10-04: 高频限流
        print("\n[TC-10-04] 高频限流")
        try:
            sm = SocialMindModule()
            sm.set_emotion_lib_query(lambda tid: {"facial": "从容", "facial_conf": 0.8, "posture": "从容", "posture_conf": 0.8})
            for _ in range(12):
                sm.query_participant("p3", ParticipantType.PEDESTRIAN, {})
            stats = sm.get_statistics()
            assert stats["total_queries"] == 12
            # 限流后应仍能正常统计，不抛异常
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-10-05: 紧急熔断
        print("\n[TC-10-05] 紧急熔断")
        try:
            sm = SocialMindModule()
            sm.emergency_shutdown()
            report = sm.query_participant("p4", ParticipantType.PEDESTRIAN, {})
            assert report.emotion is None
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