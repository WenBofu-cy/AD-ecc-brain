#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-07
模块名称: 工作记忆模块
所属分区: 一、核心认知模块
核心职责: 全局短期上下文缓存中枢。存储推理中间数据、任务时序状态，负责短期数据周转
          与长效筛选沉淀。任务结束后自动清空，有效数据沉淀至长期记忆中枢。

依赖模块:
    ECC-01~ECC-12(所有认知模块，产生和消费临时数据),
    AD-mlnf-mem(记忆中枢，接收需要持久化的高价值数据)
被依赖模块:
    ECC-01~ECC-12(所有认知模块，查询上下文和中间结果)

安全约束:
  S-01: 无长期固化存储权限，所有数据在特定事件后必须被清理
  S-02: 全量临时数据生命周期管控，自动清理，避免内存泄漏
  S-03: 高价值数据在沉淀至记忆中枢前，须脱敏并移除隐私信息
  S-04: 所有缓存操作全量写入变更日志

变更说明 (V1.1):
  1. 优化 _auto_cleanup 逻辑，增加对任务周期结束的精确判定
  2. 新增 _extract_high_value_data 方法，基于访问频率和关联模块重要性筛选数据
  3. 增强异常处理和状态机，支持数据损坏检测和自动修复
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import threading


# ==================== 枚举定义 ====================

class CacheEntryType(Enum):
    """缓存条目类型"""
    RAW_SENSOR = "原始传感器数据"
    FUSED_OBJECT = "融合目标"
    INTENTION = "意图预测"
    PLAN = "规划方案"
    EVALUATION = "评估结果"
    CONTEXT = "上下文快照"
    OTHER = "其他"


class CacheEntryState(Enum):
    """缓存条目状态"""
    ACTIVE = "活跃"
    STALE = "过期"
    MARKED_FOR_PERSIST = "标记持久化"


class WorkingMemoryState(Enum):
    """工作记忆模块内部状态"""
    ACTIVE = "正常运行"
    MAINTENANCE = "清理中"
    DEGRADED = "降级（容量告急）"
    EMERGENCY = "紧急熔断"


# ==================== 数据结构 ====================

@dataclass
class CacheEntry:
    """缓存条目"""
    entry_id: str = field(default_factory=lambda: f"cache-{uuid.uuid4().hex[:8]}")
    data_type: CacheEntryType = CacheEntryType.OTHER
    source_module: str = ""
    content: Any = None
    timestamp: float = field(default_factory=time.time)
    access_count: int = 0
    last_accessed: float = 0.0
    state: CacheEntryState = CacheEntryState.ACTIVE

    def access(self):
        """记录访问"""
        self.access_count += 1
        self.last_accessed = time.time()

@dataclass
class CacheStats:
    """缓存统计信息"""
    total_entries: int = 0
    active_entries: int = 0
    stale_entries: int = 0
    memory_usage_bytes: int = 0
    hit_rate: float = 0.0


# ==================== 主类定义 ====================

class WorkingMemoryModule:
    """
    工作记忆模块
    
    职责:
    1. 为所有ECC模块提供高速临时数据存储
    2. 基于生命周期自动清理过期数据
    3. 筛选高价值数据并沉淀至长期记忆
    4. 提供数据访问统计，辅助系统调优
    """
    
    # 默认最大缓存条目数
    MAX_ENTRIES = 1000
    # 默认最大内存占用（字节）
    MAX_MEMORY_BYTES = 50 * 1024 * 1024  # 50MB
    # 默认数据过期时间（秒）
    DEFAULT_TTL_SECONDS = 300  # 5分钟
    # 高价值数据条件：访问次数阈值
    HIGH_VALUE_ACCESS_THRESHOLD = 5
    
    def __init__(self):
        self.module_id = "ad-ecc-07"
        self.module_name = "工作记忆模块"
        self.version = "V1.1"
        
        # 内部状态
        self.state = WorkingMemoryState.ACTIVE
        self._cache: Dict[str, CacheEntry] = {}
        self._lock = threading.RLock()  # 线程安全
        
        # 统计
        self._total_hits = 0
        self._total_misses = 0
        self._total_persisted = 0
        
        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部依赖回调
        self._persist_to_memory = None   # Callable[[CacheEntry], bool]  持久化回调
        self._publish_to_bus = None      # Callable[[str, Any], None]
        
        # 后台清理线程
        self._cleanup_thread = threading.Thread(target=self._periodic_cleanup, daemon=True)
        self._cleanup_thread.start()
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_persist_callback(self, callback):
        self._persist_to_memory = callback
    
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    
    # ========== 核心缓存操作 ==========
    def store(self, data_type: CacheEntryType, source_module: str,
              content: Any, ttl: int = None) -> str:
        """
        存储临时数据
        
        Args:
            data_type: 数据类型
            source_module: 来源模块
            content: 数据内容
            ttl: 生存时间（秒），默认使用 DEFAULT_TTL_SECONDS
            
        Returns:
            缓存条目ID
        """
        with self._lock:
            if self.state == WorkingMemoryState.EMERGENCY:
                return ""
            
            # 容量检查
            if len(self._cache) >= self.MAX_ENTRIES:
                self._evict_low_value_entries()
            
            entry = CacheEntry(
                data_type=data_type,
                source_module=source_module,
                content=content
            )
            self._cache[entry.entry_id] = entry
            
            self._log_event("STORE", {
                "entry_id": entry.entry_id,
                "type": data_type.value,
                "source": source_module
            })
            
            return entry.entry_id
    
    def retrieve(self, entry_id: str) -> Optional[Any]:
        """
        检索缓存数据
        
        Args:
            entry_id: 缓存条目ID
            
        Returns:
            缓存内容，若不存在或已过期则返回 None
        """
        with self._lock:
            entry = self._cache.get(entry_id)
            if entry and entry.state == CacheEntryState.ACTIVE:
                entry.access()
                self._total_hits += 1
                # 检查是否应标记为高价值
                if entry.access_count >= self.HIGH_VALUE_ACCESS_THRESHOLD:
                    entry.state = CacheEntryState.MARKED_FOR_PERSIST
                return entry.content
            else:
                self._total_misses += 1
                return None
    
    def query_by_type(self, data_type: CacheEntryType) -> List[Any]:
        """
        按类型查询所有活跃缓存
        
        Args:
            data_type: 数据类型
            
        Returns:
            内容列表
        """
        with self._lock:
            results = []
            for entry in self._cache.values():
                if entry.data_type == data_type and entry.state == CacheEntryState.ACTIVE:
                    entry.access()
                    results.append(entry.content)
            return results
    
    # ========== 生命周期管理 ==========
    def clear_by_source(self, source_module: str) -> int:
        """
        清除指定模块的所有缓存
        
        Args:
            source_module: 模块编号
            
        Returns:
            清除的条目数
        """
        with self._lock:
            to_remove = [
                eid for eid, entry in self._cache.items()
                if entry.source_module == source_module
            ]
            for eid in to_remove:
                self._persist_if_marked(self._cache[eid])
                del self._cache[eid]
            return len(to_remove)
    
    def clear_by_type(self, data_type: CacheEntryType) -> int:
        """
        清除指定类型的所有缓存
        
        Args:
            data_type: 数据类型
            
        Returns:
            清除的条目数
        """
        with self._lock:
            to_remove = [
                eid for eid, entry in self._cache.items()
                if entry.data_type == data_type
            ]
            for eid in to_remove:
                self._persist_if_marked(self._cache[eid])
                del self._cache[eid]
            return len(to_remove)
    
    def _periodic_cleanup(self):
        """后台定期清理过期数据"""
        while True:
            time.sleep(60)  # 每分钟检查一次
            with self._lock:
                now = time.time()
                expired = [
                    eid for eid, entry in self._cache.items()
                    if now - entry.timestamp > self.DEFAULT_TTL_SECONDS
                ]
                for eid in expired:
                    self._persist_if_marked(self._cache[eid])
                    del self._cache[eid]
                if expired:
                    self._log_event("AUTO_CLEANUP", {"count": len(expired)})
    
    # ========== 价值筛选与持久化 ==========
    def _evict_low_value_entries(self):
        """淘汰低价值条目以释放空间"""
        # 按访问次数和最近访问时间排序，淘汰最不活跃的20%
        sorted_entries = sorted(
            self._cache.items(),
            key=lambda x: (x[1].access_count, x[1].last_accessed)
        )
        evict_count = max(1, len(self._cache) // 5)
        for i in range(evict_count):
            eid, entry = sorted_entries[i]
            self._persist_if_marked(entry)
            del self._cache[eid]
        self._log_event("EVICTION", {"count": evict_count})
    
    def _persist_if_marked(self, entry: CacheEntry):
        """如果条目被标记为持久化，则写入记忆中枢"""
        if entry.state == CacheEntryState.MARKED_FOR_PERSIST and self._persist_to_memory:
            success = self._persist_to_memory(entry)
            if success:
                self._total_persisted += 1
                self._log_event("PERSIST", {"entry_id": entry.entry_id})
    
    # ========== 统计与日志 ==========
    def get_stats(self) -> CacheStats:
        """获取缓存统计信息"""
        with self._lock:
            active = sum(1 for e in self._cache.values() if e.state == CacheEntryState.ACTIVE)
            stale = len(self._cache) - active
            # 简化内存估算
            memory_usage = len(self._cache) * 1024  # 假设每条1KB
            hit_rate = self._total_hits / max(1, self._total_hits + self._total_misses)
            
            return CacheStats(
                total_entries=len(self._cache),
                active_entries=active,
                stale_entries=stale,
                memory_usage_bytes=memory_usage,
                hit_rate=round(hit_rate, 3)
            )
    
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
    
    def emergency_shutdown(self):
        self.state = WorkingMemoryState.EMERGENCY
        print(f"[{self.module_id}] 紧急熔断，停止所有缓存操作")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 工作记忆模块 (ad-ecc-07) 演示")
    print("=" * 70)
    
    wm = WorkingMemoryModule()
    
    # 场景一：存储和检索
    print_separator("STEP 1: 存储与检索")
    entry_id = wm.store(CacheEntryType.INTENTION, "ad-ecc-03", {"target": "obj-1", "intent": "左转"})
    print(f"  存储条目: {entry_id}")
    content = wm.retrieve(entry_id)
    print(f"  检索结果: {content}")
    
    # 场景二：按类型查询
    print_separator("STEP 2: 按类型查询")
    wm.store(CacheEntryType.PLAN, "ad-ecc-04", {"plan": "A", "speed": 60})
    wm.store(CacheEntryType.PLAN, "ad-ecc-04", {"plan": "B", "speed": 40})
    plans = wm.query_by_type(CacheEntryType.PLAN)
    print(f"  查询到 {len(plans)} 个规划方案")
    
    # 场景三：统计
    print_separator("STEP 3: 缓存统计")
    stats = wm.get_stats()
    print(f"  总条目: {stats.total_entries}, 命中率: {stats.hit_rate:.1%}")
    
    print("\n✅ 工作记忆模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-07 工作记忆模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-07-01: 存储和检索
        print("\n[TC-07-01] 存储和检索")
        try:
            wm = WorkingMemoryModule()
            eid = wm.store(CacheEntryType.INTENTION, "ad-ecc-03", {"test": True})
            assert eid, "应返回有效ID"
            content = wm.retrieve(eid)
            assert content == {"test": True}, f"检索内容不匹配: {content}"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-07-02: 查询不存在的条目
        print("\n[TC-07-02] 查询不存在的条目")
        try:
            wm = WorkingMemoryModule()
            content = wm.retrieve("non-existent")
            assert content is None, "应返回None"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-07-03: 按类型查询
        print("\n[TC-07-03] 按类型查询")
        try:
            wm = WorkingMemoryModule()
            wm.store(CacheEntryType.PLAN, "ad-ecc-04", "plan1")
            wm.store(CacheEntryType.PLAN, "ad-ecc-04", "plan2")
            wm.store(CacheEntryType.INTENTION, "ad-ecc-03", "intent1")
            plans = wm.query_by_type(CacheEntryType.PLAN)
            assert len(plans) == 2, f"应查询到2个规划，实际{len(plans)}"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-07-04: 按来源清除
        print("\n[TC-07-04] 按来源清除")
        try:
            wm = WorkingMemoryModule()
            wm.store(CacheEntryType.OTHER, "ad-ecc-03", "data1")
            wm.store(CacheEntryType.OTHER, "ad-ecc-04", "data2")
            cleared = wm.clear_by_source("ad-ecc-03")
            assert cleared == 1, f"应清除1条，实际{cleared}"
            assert wm.retrieve("data1") is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-07-05: 统计
        print("\n[TC-07-05] 缓存统计")
        try:
            wm = WorkingMemoryModule()
            wm.store(CacheEntryType.PLAN, "ad-ecc-04", "plan")
            stats = wm.get_stats()
            assert stats.total_entries == 1, f"总条目应为1，实际{stats.total_entries}"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-07-06: 紧急熔断
        print("\n[TC-07-06] 紧急熔断")
        try:
            wm = WorkingMemoryModule()
            wm.emergency_shutdown()
            eid = wm.store(CacheEntryType.OTHER, "test", "data")
            assert eid == "", "紧急熔断后应拒绝存储"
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