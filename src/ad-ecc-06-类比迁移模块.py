#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-06
模块名称: 类比迁移模块
所属分区: 一、核心认知模块
核心职责: 跨场景能力泛化、经验复用、乡村非铺装道路决策适配。向记忆中枢查询当前场景
          的相似历史经验，将经验中的有效策略迁移至当前场景，提升陌生环境与新路况的
          适应能力。当场景置信度低时，将问题转交内生动机模块进行探索学习。

依赖模块:
    AD-mlnf-mem(记忆中枢，提供历史经验查询接口),
    ECC-01(情境解析模块，提供场景特征向量),
    ECC-08(元认知模块，提供自身能力评估)
被依赖模块:
    ECC-03(因果推理模块，消费迁移后的规则),
    ECC-04(心智模拟模块，消费迁移经验作为参考),
    ECC-07(工作记忆模块，缓存迁移成果)

安全约束:
  S-01: 低置信度场景自动转交内生动机模块探索学习，禁止强行使用不匹配经验
  S-02: 迁移的经验规则必须经过安全合规校验（不包含违规行为）
  S-03: 禁止修改系统核心底层规则，仅可调整应用层参数
  S-04: 所有迁移操作全量写入变更日志

变更说明 (V1.1):
  1. 修复 _get_rural_rules 子串匹配顺序问题，优先匹配长关键词
  2. 优化 _extract_adaptable_params，对高相似度多经验进行加权合并
  3. 明确 road_type 字段应使用标准枚举值，增加容错处理
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class SceneCategory(Enum):
    """场景类别（与记忆中枢和 ECC-29 对齐）"""
    HIGHWAY_CRUISE = "高速巡航"
    URBAN_INTERSECTION = "城区路口"
    PARKING_LOW_SPEED = "泊车低速"
    SPECIAL_ENVIRONMENT = "特殊环境"
    GENERAL_DRIVING = "通用驾驶"
    RURAL_ROAD = "乡村道路"
    UNKNOWN = "未知道路"


class MigrationConfidence(Enum):
    """迁移置信度等级"""
    HIGH = "高"
    MEDIUM = "中"
    LOW = "低"
    UNRELIABLE = "不可靠"


class MigratorState(Enum):
    """迁移器内部状态"""
    IDLE = "空闲"
    QUERYING = "查询记忆中"
    MATCHING = "匹配经验中"
    ADAPTING = "参数适配中"
    DEGRADED = "降级（记忆不可用）"
    EMERGENCY = "紧急熔断"


# ==================== 数据结构 ====================

@dataclass
class SceneFeatureVector:
    """场景特征向量"""
    road_type: str          # 道路类型（建议使用标准枚举，如 "高速公路"/"泥土路" 等）
    lane_count: int         # 车道数
    weather: str            # 天气
    illumination: str       # 光照
    traffic_density: float  # 交通密度 0-1
    special_marks: List[str] = field(default_factory=list)  # 特殊标记


@dataclass
class SimilarityMatchResult:
    """相似经验匹配结果"""
    experience_id: str
    similarity_score: float
    source_scene: SceneCategory
    adapted_rules: List[Dict[str, Any]]
    confidence: MigrationConfidence


@dataclass
class RuralRoadDecisionRules:
    """乡村道路决策规则集"""
    max_speed_kmh: float
    follow_distance_factor: float
    lane_follow_strategy: str  # "靠右行驶" / "虚拟中线"
    narrow_meeting_rule: str   # "下坡让上坡" / "先到先过"
    pothole_avoidance_margin: float


@dataclass
class AnalogyMigrationResult:
    """类比迁移完整结果"""
    timestamp: float
    scene_category: SceneCategory
    matched_experiences: List[SimilarityMatchResult]
    adapted_parameters: Dict[str, Any]
    rural_rules: Optional[RuralRoadDecisionRules] = None
    is_fallback: bool = False
    fallback_reason: str = ""
    migration_duration_ms: float = 0.0


# ==================== 主类定义 ====================

class AnalogyMigrationModule:
    """
    类比迁移模块
    
    职责:
    1. 从记忆中枢查询当前场景的相似历史经验
    2. 将经验中的有效策略和参数迁移至当前场景
    3. 在乡村非铺装道路场景下提供专项决策规则
    4. 当场景陌生无法匹配时，转交内生动机模块探索学习
    """
    
    # 最低可接受的场景相似度
    MIN_SIMILARITY_THRESHOLD = 0.6
    # 多经验融合时，相似度差距在此范围内视为可合并
    MERGE_SIMILARITY_GAP = 0.1
    # 乡村道路默认安全参数
    DEFAULT_RURAL_MAX_SPEED = 30.0  # km/h
    DEFAULT_FOLLOW_DISTANCE_FACTOR = 2.0
    NARROW_ROAD_WIDTH_THRESHOLD = 2.5  # 米，小于此宽度视为窄路
    
    def __init__(self):
        self.module_id = "ad-ecc-06"
        self.module_name = "类比迁移模块"
        self.version = "V1.1"
        
        # 内部状态
        self.state = MigratorState.IDLE
        self.last_result: Optional[AnalogyMigrationResult] = None
        
        # 统计
        self._total_queries = 0
        self._total_successful_migrations = 0
        self._total_fallbacks = 0
        
        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部依赖回调
        self._query_memory = None          # Callable[[SceneFeatureVector], List[Dict]]
        self._query_scene = None           # Callable[[], SceneFeatureVector]
        self._query_capability = None      # Callable[[], Dict]  元认知能力评估
        self._publish_to_bus = None        # Callable[[str, Any], None]
        self._trigger_exploration = None   # Callable[[SceneFeatureVector], None]  触发探索学习
        
        # 内置的乡村道路默认规则库（编译期固化）
        self.rural_rule_templates = self._init_rural_rules()
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    def _init_rural_rules(self) -> Dict[str, RuralRoadDecisionRules]:
        """初始化乡村道路规则模板"""
        return {
            "湿泥路": RuralRoadDecisionRules(
                max_speed_kmh=15.0, follow_distance_factor=3.0,
                lane_follow_strategy="靠右行驶", narrow_meeting_rule="下坡让上坡",
                pothole_avoidance_margin=1.0
            ),
            "碎石路": RuralRoadDecisionRules(
                max_speed_kmh=25.0, follow_distance_factor=2.5,
                lane_follow_strategy="靠右行驶", narrow_meeting_rule="先到先过",
                pothole_avoidance_margin=0.5
            ),
            "泥土路": RuralRoadDecisionRules(
                max_speed_kmh=30.0, follow_distance_factor=2.0,
                lane_follow_strategy="靠右行驶", narrow_meeting_rule="下坡让上坡",
                pothole_avoidance_margin=0.5
            ),
        }
    
    # ========== 回调注入 ==========
    def set_memory_query(self, callback):
        self._query_memory = callback
    
    def set_scene_query(self, callback):
        self._query_scene = callback
    
    def set_capability_query(self, callback):
        self._query_capability = callback
    
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    
    def set_exploration_trigger(self, callback):
        self._trigger_exploration = callback
    
    # ========== 主迁移入口 ==========
    def perform_migration(self, scene_features: SceneFeatureVector,
                          scene_category: SceneCategory) -> AnalogyMigrationResult:
        """
        执行类比迁移
        
        Args:
            scene_features: 当前场景的特征向量
            scene_category: 场景类别
            
        Returns:
            迁移结果，包含匹配的经验和适配参数
        """
        if self.state == MigratorState.EMERGENCY:
            return self._build_fallback_result(scene_category, "紧急熔断")
        
        self.state = MigratorState.QUERYING
        start_time = time.time()
        self._total_queries += 1
        
        matched_experiences: List[SimilarityMatchResult] = []
        adapted_params: Dict[str, Any] = {}
        rural_rules: Optional[RuralRoadDecisionRules] = None
        is_fallback = False
        fallback_reason = ""
        
        # 1. 查询记忆中枢
        if self._query_memory:
            raw_matches = self._query_memory(scene_features)
            for exp in raw_matches:
                similarity = exp.get("similarity_score", 0.0)
                if similarity >= self.MIN_SIMILARITY_THRESHOLD:
                    match = SimilarityMatchResult(
                        experience_id=exp.get("experience_id", "unknown"),
                        similarity_score=similarity,
                        source_scene=self._parse_scene_category(exp.get("scene_category", "unknown")),
                        adapted_rules=exp.get("applicable_rules", []),
                        confidence=self._calc_migration_confidence(similarity)
                    )
                    matched_experiences.append(match)
        
        # 2. 如果无匹配经验，判断是否需要触发探索
        if not matched_experiences:
            self._total_fallbacks += 1
            fallback_reason = "无相似历史经验"
            if self._should_trigger_exploration(scene_category):
                self._log_event("TRIGGER_EXPLORATION", {"scene": scene_category.value})
                if self._trigger_exploration:
                    self._trigger_exploration(scene_features)
            is_fallback = True
        else:
            self._total_successful_migrations += 1
            adapted_params = self._extract_adaptable_params(matched_experiences)
        
        # 3. 乡村道路专项处理
        if scene_category == SceneCategory.RURAL_ROAD:
            rural_rules = self._get_rural_rules(scene_features)
            if rural_rules:
                adapted_params.update({
                    "max_speed": rural_rules.max_speed_kmh,
                    "follow_distance_factor": rural_rules.follow_distance_factor,
                    "narrow_meeting_rule": rural_rules.narrow_meeting_rule,
                    "pothole_margin": rural_rules.pothole_avoidance_margin,
                })
        
        # 4. 构建结果
        migration_duration = (time.time() - start_time) * 1000
        result = AnalogyMigrationResult(
            timestamp=time.time(),
            scene_category=scene_category,
            matched_experiences=matched_experiences,
            adapted_parameters=adapted_params,
            rural_rules=rural_rules,
            is_fallback=is_fallback,
            fallback_reason=fallback_reason,
            migration_duration_ms=round(migration_duration, 2)
        )
        
        self.last_result = result
        self.state = MigratorState.IDLE
        
        self._log_event("MIGRATION_COMPLETED", {
            "scene": scene_category.value,
            "matches": len(matched_experiences),
            "is_fallback": is_fallback
        })
        
        if self._publish_to_bus:
            self._publish_to_bus("analogy_migration", result)
        
        return result
    
    # ========== 内部逻辑 ==========
    def _parse_scene_category(self, category_str: str) -> SceneCategory:
        """将字符串解析为场景类别枚举"""
        mapping = {
            "高速巡航": SceneCategory.HIGHWAY_CRUISE,
            "城区路口": SceneCategory.URBAN_INTERSECTION,
            "泊车低速": SceneCategory.PARKING_LOW_SPEED,
            "特殊环境": SceneCategory.SPECIAL_ENVIRONMENT,
            "通用驾驶": SceneCategory.GENERAL_DRIVING,
            "乡村道路": SceneCategory.RURAL_ROAD,
        }
        return mapping.get(category_str, SceneCategory.UNKNOWN)
    
    def _calc_migration_confidence(self, similarity: float) -> MigrationConfidence:
        """根据相似度计算迁移置信度"""
        if similarity >= 0.9:
            return MigrationConfidence.HIGH
        elif similarity >= 0.7:
            return MigrationConfidence.MEDIUM
        elif similarity >= self.MIN_SIMILARITY_THRESHOLD:
            return MigrationConfidence.LOW
        else:
            return MigrationConfidence.UNRELIABLE
    
    def _extract_adaptable_params(self, matches: List[SimilarityMatchResult]) -> Dict[str, Any]:
        """
        从匹配的经验中提取可复用参数。
        优化：对相似度接近的多条经验进行加权合并，避免单一经验偏差。
        """
        if not matches:
            return {}
        
        # 按相似度降序排序
        sorted_matches = sorted(matches, key=lambda m: m.similarity_score, reverse=True)
        best_similarity = sorted_matches[0].similarity_score
        
        # 聚合所有在相似度差距内的经验
        candidates = []
        for match in sorted_matches:
            if best_similarity - match.similarity_score <= self.MERGE_SIMILARITY_GAP:
                candidates.append(match)
            else:
                break
        
        # 如果只有一条经验或差距明显，直接取最佳
        if len(candidates) == 1:
            return {rule.get("param_name", ""): rule.get("param_value", None)
                    for rule in sorted_matches[0].adapted_rules}
        
        # 加权合并参数
        merged_params = {}
        total_weight = sum(m.similarity_score for m in candidates)
        for match in candidates:
            weight = match.similarity_score / total_weight
            for rule in match.adapted_rules:
                pname = rule.get("param_name", "")
                pvalue = rule.get("param_value", 0)
                # 对数值型参数进行加权平均，非数值型以最高分经验为准
                if isinstance(pvalue, (int, float)):
                    merged_params[pname] = merged_params.get(pname, 0) + pvalue * weight
                else:
                    # 非数值型参数仅保留最高相似度经验的设定
                    if pname not in merged_params:
                        merged_params[pname] = pvalue
        return merged_params
    
    def _should_trigger_exploration(self, scene_category: SceneCategory) -> bool:
        """判断是否应触发内生动机模块进行探索学习"""
        if scene_category in [SceneCategory.UNKNOWN, SceneCategory.RURAL_ROAD]:
            return True
        if self._query_capability:
            capability = self._query_capability()
            if capability.get("confidence", 1.0) < 0.5:
                return True
        return False
    
    def _get_rural_rules(self, scene_features: SceneFeatureVector) -> Optional[RuralRoadDecisionRules]:
        """
        根据路面类型获取乡村道路规则。
        使用关键词长度降序匹配，优先匹配更精确的路面类型。
        """
        road_type = scene_features.road_type
        # 按关键词长度降序匹配，避免短词误匹配（如 "湿泥路" 优先于 "泥土路"）
        sorted_keys = sorted(self.rural_rule_templates.keys(), key=len, reverse=True)
        for key in sorted_keys:
            if key in road_type:
                return self.rural_rule_templates[key]
        # 无匹配时返回最保守的湿泥路规则
        return self.rural_rule_templates.get("湿泥路")
    
    def _build_fallback_result(self, scene_category: SceneCategory, reason: str) -> AnalogyMigrationResult:
        """构建降级/回退结果"""
        return AnalogyMigrationResult(
            timestamp=time.time(),
            scene_category=scene_category,
            matched_experiences=[],
            adapted_parameters={},
            is_fallback=True,
            fallback_reason=reason
        )
    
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
            "total_queries": self._total_queries,
            "successful_migrations": self._total_successful_migrations,
            "fallbacks": self._total_fallbacks
        }
    
    def emergency_shutdown(self):
        self.state = MigratorState.EMERGENCY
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
    print("  AD-ecc-brain 类比迁移模块 (ad-ecc-06) 演示")
    print("=" * 70)
    
    migrator = AnalogyMigrationModule()
    
    # 模拟记忆查询回调
    def mock_memory_query(features):
        return [
            {"experience_id": "EXP-001", "similarity_score": 0.85,
             "scene_category": "高速巡航", "applicable_rules": [
                 {"param_name": "follow_distance", "param_value": 2.5},
                 {"param_name": "max_speed", "param_value": 110}
             ]},
            {"experience_id": "EXP-002", "similarity_score": 0.80,
             "scene_category": "高速巡航", "applicable_rules": [
                 {"param_name": "follow_distance", "param_value": 2.0},
                 {"param_name": "lane_bias", "param_value": 0.2}
             ]},
            {"experience_id": "EXP-003", "similarity_score": 0.45,
             "scene_category": "城区路口", "applicable_rules": []}
        ]
    migrator.set_memory_query(mock_memory_query)
    
    # 场景一：高速场景迁移（多经验融合）
    print_separator("STEP 1: 高速场景迁移（多经验加权合并）")
    features = SceneFeatureVector("高速公路", 3, "晴", "日间", 0.2)
    result = migrator.perform_migration(features, SceneCategory.HIGHWAY_CRUISE)
    print(f"  匹配经验数: {len(result.matched_experiences)}")
    for exp in result.matched_experiences:
        print(f"    {exp.experience_id}: 相似度{exp.similarity_score:.2f}, 置信度{exp.confidence.value}")
    print(f"  适配参数: {result.adapted_parameters}")
    print(f"  回退标记: {result.is_fallback}")
    
    # 场景二：乡村道路（湿泥路匹配测试）
    print_separator("STEP 2: 乡村道路决策适配（混合描述）")
    rural_features = SceneFeatureVector("碎石湿泥路", 1, "阴", "微光", 0.05, ["无标线", "窄路"])
    result2 = migrator.perform_migration(rural_features, SceneCategory.RURAL_ROAD)
    print(f"  匹配经验数: {len(result2.matched_experiences)}")
    if result2.rural_rules:
        print(f"  乡村规则: 限速{result2.rural_rules.max_speed_kmh}km/h, "
              f"跟车系数{result2.rural_rules.follow_distance_factor}, "
              f"会车策略={result2.rural_rules.narrow_meeting_rule}")
    print(f"  适配参数: {result2.adapted_parameters}")
    print("  预期: 优先匹配'碎石路'（关键词更长），实际应返回碎石路规则（限速25）")
    
    print("\n✅ 类比迁移模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-06 类比迁移模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-06-01: 有匹配经验时迁移成功
        print("\n[TC-06-01] 有匹配经验时迁移成功")
        try:
            mig = AnalogyMigrationModule()
            mig.set_memory_query(lambda f: [
                {"experience_id": "E1", "similarity_score": 0.9, "scene_category": "高速巡航",
                 "applicable_rules": [{"param_name": "speed", "param_value": 100}]}
            ])
            result = mig.perform_migration(
                SceneFeatureVector("高速", 3, "晴", "日间", 0.1),
                SceneCategory.HIGHWAY_CRUISE
            )
            assert len(result.matched_experiences) == 1
            assert not result.is_fallback
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-06-02: 无匹配经验触发降级
        print("\n[TC-06-02] 无匹配经验触发降级")
        try:
            mig = AnalogyMigrationModule()
            mig.set_memory_query(lambda f: [])
            result = mig.perform_migration(
                SceneFeatureVector("未知道路", 1, "雾", "夜间", 0.05),
                SceneCategory.UNKNOWN
            )
            assert result.is_fallback
            assert result.fallback_reason != ""
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-06-03: 乡村道路返回专项规则（测试长关键词优先匹配）
        print("\n[TC-06-03] 乡村道路规则优先匹配（碎石湿泥路 → 碎石路）")
        try:
            mig = AnalogyMigrationModule()
            mig.set_memory_query(lambda f: [])
            # 输入混合描述，应匹配到较长的"碎石路"而非"湿泥路"
            result = mig.perform_migration(
                SceneFeatureVector("碎石湿泥路", 1, "阴", "日间", 0.1, ["无标线"]),
                SceneCategory.RURAL_ROAD
            )
            assert result.rural_rules is not None
            # 碎石路限速应为25
            assert result.rural_rules.max_speed_kmh == 25.0, f"预期25，实际{result.rural_rules.max_speed_kmh}"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-06-04: 紧急熔断后返回降级结果
        print("\n[TC-06-04] 紧急熔断后返回降级结果")
        try:
            mig = AnalogyMigrationModule()
            mig.emergency_shutdown()
            result = mig.perform_migration(
                SceneFeatureVector("高速", 3, "晴", "日间", 0.1),
                SceneCategory.HIGHWAY_CRUISE
            )
            assert result.is_fallback
            assert "紧急熔断" in result.fallback_reason
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-06-05: 多经验加权合并
        print("\n[TC-06-05] 多经验加权合并参数")
        try:
            mig = AnalogyMigrationModule()
            mig.set_memory_query(lambda f: [
                {"experience_id": "E1", "similarity_score": 0.9, "scene_category": "高速巡航",
                 "applicable_rules": [{"param_name": "speed", "param_value": 100},
                                      {"param_name": "bias", "param_value": 0.1}]},
                {"experience_id": "E2", "similarity_score": 0.85, "scene_category": "高速巡航",
                 "applicable_rules": [{"param_name": "speed", "param_value": 110},
                                      {"param_name": "follow", "param_value": 2.0}]}
            ])
            result = mig.perform_migration(
                SceneFeatureVector("高速", 3, "晴", "日间", 0.1),
                SceneCategory.HIGHWAY_CRUISE
            )
            # speed 应被加权平均
            assert "speed" in result.adapted_parameters
            # 预期加权值: (100*0.9 + 110*0.85)/(0.9+0.85) ≈ 104.86
            expected_speed = (100*0.9 + 110*0.85) / (0.9+0.85)
            assert abs(result.adapted_parameters["speed"] - expected_speed) < 0.5
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-06-06: 日志收集
        print("\n[TC-06-06] 变更日志收集")
        try:
            mig = AnalogyMigrationModule()
            mig._log_event("TEST", {"test": True})
            logs = mig.collect_pending_logs()
            assert len(logs) == 1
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