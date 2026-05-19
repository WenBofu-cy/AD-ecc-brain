#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AD-ecc-brain 模块注册表

管理全部 47 个 ECC 模块的实例、状态与依赖关系。
与 AD-mlnf-mem 的 module_registry 风格完全统一。

特性:
- 模块实例注册与检索
- 模块运行状态追踪（ACTIVE / DEGRADED / STOPPED）
- 批量初始化与状态汇总
- 模块间依赖校验

版本：V1.0
原创提出者：文波福
开源协议：CC BY 4.0
"""

from typing import Dict, Any, Optional, List


class ModuleRegistry:
    """ECC 模块注册表"""
    
    def __init__(self):
        self._modules: Dict[str, Any] = {}
        self._status: Dict[str, str] = {}
        self._dependencies: Dict[str, List[str]] = {}
    
    def register(self, module_id: str, instance: Any,
                 depends_on: Optional[List[str]] = None) -> None:
        """注册模块实例"""
        self._modules[module_id] = instance
        self._status[module_id] = "ACTIVE"
        if depends_on:
            self._dependencies[module_id] = depends_on
        print(f"[ModuleRegistry] 注册模块: {module_id}")
    
    def get(self, module_id: str) -> Optional[Any]:
        """获取模块实例"""
        return self._modules.get(module_id)
    
    def set_status(self, module_id: str, status: str) -> None:
        """更新模块状态"""
        if module_id in self._modules:
            self._status[module_id] = status
    
    def get_status(self, module_id: str) -> str:
        """获取模块状态"""
        return self._status.get(module_id, "UNKNOWN")
    
    def get_all_modules(self) -> Dict[str, Any]:
        """获取所有模块实例"""
        return self._modules.copy()
    
    def get_all_statuses(self) -> Dict[str, str]:
        """获取所有模块状态"""
        return self._status.copy()
    
    def get_module_count(self) -> int:
        """获取已注册模块数量"""
        return len(self._modules)
    
    def list_all_modules(self) -> List[str]:
        """列出所有已注册模块编号"""
        return sorted(self._modules.keys())
    
    def check_dependencies(self) -> List[str]:
        """校验模块依赖，返回缺失的模块编号列表"""
        missing = []
        for module_id, deps in self._dependencies.items():
            for dep in deps:
                if dep not in self._modules:
                    missing.append(f"{module_id} → {dep}")
        return missing


# ==================== 全局注册表 ====================

ecc_registry = ModuleRegistry()


# ==================== 模块清单（47个） ====================

MODULE_LIST = [
    # 核心认知模块 (01-12)
    "ad-ecc-01", "ad-ecc-02", "ad-ecc-03", "ad-ecc-04",
    "ad-ecc-05", "ad-ecc-06", "ad-ecc-07", "ad-ecc-08",
    "ad-ecc-09", "ad-ecc-10", "ad-ecc-11", "ad-ecc-12",
    # 决策输出 (13-16)
    "ad-ecc-13", "ad-ecc-14", "ad-ecc-15", "ad-ecc-16",
    # 车辆状态管理 (17-19)
    "ad-ecc-17", "ad-ecc-18", "ad-ecc-19",
    # 系统运维 (20-23)
    "ad-ecc-20", "ad-ecc-21", "ad-ecc-22", "ad-ecc-23",
    # 乡村道路专项 (24-28)
    "ad-ecc-24", "ad-ecc-25", "ad-ecc-26", "ad-ecc-27", "ad-ecc-28",
    # 驾驶场景分类 (29)
    "ad-ecc-29",
    # ECC-12 专项展开 (30-34)
    "ad-ecc-30", "ad-ecc-31", "ad-ecc-32", "ad-ecc-33", "ad-ecc-34",
    # 感知专项 (35-36)
    "ad-ecc-35", "ad-ecc-36",
    # 决策专项 (37-40)
    "ad-ecc-37", "ad-ecc-38", "ad-ecc-39", "ad-ecc-40",
    # 安全专项 (41-43)
    "ad-ecc-41", "ad-ecc-42", "ad-ecc-43",
    # 系统运维与传感器 (44-46)
    "ad-ecc-44", "ad-ecc-45", "ad-ecc-46",
    # 人机交互与乘客体验 (47)
    "ad-ecc-47",
]


def get_module_info(module_id: str) -> Optional[Dict[str, Any]]:
    """获取模块基本信息"""
    info_map = {
        "ad-ecc-01": {"name": "情境解析模块", "zone": "核心认知"},
        "ad-ecc-02": {"name": "目标管理模块", "zone": "核心认知"},
        "ad-ecc-03": {"name": "因果推理模块", "zone": "核心认知"},
        "ad-ecc-04": {"name": "心智模拟模块", "zone": "核心认知"},
        "ad-ecc-05": {"name": "伦理仲裁模块", "zone": "核心认知"},
        "ad-ecc-06": {"name": "类比迁移模块", "zone": "核心认知"},
        "ad-ecc-07": {"name": "工作记忆模块", "zone": "核心认知"},
        "ad-ecc-08": {"name": "元认知模块", "zone": "核心认知"},
        "ad-ecc-09": {"name": "内生动机模块", "zone": "核心认知"},
        "ad-ecc-10": {"name": "社会心智模块", "zone": "核心认知"},
        "ad-ecc-11": {"name": "抽象创造模块", "zone": "核心认知"},
        "ad-ecc-12": {"name": "资源全域调度模块", "zone": "核心认知"},
        "ad-ecc-13": {"name": "决策输出单元", "zone": "决策输出"},
        "ad-ecc-14": {"name": "标准化意图格式封装单元", "zone": "决策输出"},
        "ad-ecc-15": {"name": "驾驶风格适配单元", "zone": "决策输出"},
        "ad-ecc-16": {"name": "意图下发接口单元", "zone": "决策输出"},
        "ad-ecc-17": {"name": "车辆基础状态感知单元", "zone": "车辆状态管理"},
        "ad-ecc-18": {"name": "续航里程估算单元", "zone": "车辆状态管理"},
        "ad-ecc-19": {"name": "故障分级判定单元", "zone": "车辆状态管理"},
        "ad-ecc-20": {"name": "决策摘要生成单元", "zone": "系统运维"},
        "ad-ecc-21": {"name": "冷启动全车自检编排单元", "zone": "系统运维"},
        "ad-ecc-22": {"name": "OTA升级管控单元", "zone": "系统运维"},
        "ad-ecc-23": {"name": "行车日志与责任判定数据留存单元", "zone": "系统运维"},
        "ad-ecc-24": {"name": "非铺装道路场景识别单元", "zone": "乡村道路"},
        "ad-ecc-25": {"name": "路面可通过性判定单元", "zone": "乡村道路"},
        "ad-ecc-26": {"name": "窄路会车策略单元", "zone": "乡村道路"},
        "ad-ecc-27": {"name": "坑洼障碍局部避让单元", "zone": "乡村道路"},
        "ad-ecc-28": {"name": "无标线路段虚拟车道划分单元", "zone": "乡村道路"},
        "ad-ecc-29": {"name": "驾驶场景分类单元", "zone": "场景分类"},
        "ad-ecc-30": {"name": "多目标路权排序单元", "zone": "路权与调度"},
        "ad-ecc-31": {"name": "障碍物清障分级求助单元", "zone": "路权与调度"},
        "ad-ecc-32": {"name": "车载辅助设备管控单元", "zone": "路权与调度"},
        "ad-ecc-33": {"name": "远程车主通信单元", "zone": "路权与调度"},
        "ad-ecc-34": {"name": "V2X协同通信接口单元", "zone": "路权与调度"},
        "ad-ecc-35": {"name": "特种车辆检测与让行单元", "zone": "感知专项"},
        "ad-ecc-36": {"name": "施工区与事故现场识别及应对单元", "zone": "感知专项"},
        "ad-ecc-37": {"name": "环岛通行决策单元", "zone": "决策专项"},
        "ad-ecc-38": {"name": "匝道汇入汇出决策单元", "zone": "决策专项"},
        "ad-ecc-39": {"name": "无保护左转决策单元", "zone": "决策专项"},
        "ad-ecc-40": {"name": "高速公路编队行驶单元", "zone": "决策专项"},
        "ad-ecc-41": {"name": "紧急制动预触发单元", "zone": "安全专项"},
        "ad-ecc-42": {"name": "碰撞后自动响应单元", "zone": "安全专项"},
        "ad-ecc-43": {"name": "数据记录与事故重建单元", "zone": "安全专项"},
        "ad-ecc-44": {"name": "传感器自清洁与维护单元", "zone": "传感器运维"},
        "ad-ecc-45": {"name": "冷启动全车自检编排单元", "zone": "传感器运维"},
        "ad-ecc-46": {"name": "OTA升级管控单元", "zone": "传感器运维"},
        "ad-ecc-47": {"name": "乘客舒适度评估与调节单元", "zone": "人机交互"},
    }
    return info_map.get(module_id)


def get_module_count() -> int:
    """获取模块总数"""
    return len(MODULE_LIST)


def list_all_modules() -> List[str]:
    """列出所有模块编号"""
    return MODULE_LIST.copy()


# ==================== 单元测试 ====================

if __name__ == "__main__":
    print("=" * 60)
    print("ModuleRegistry 模块注册表 单元测试")
    print("=" * 60)
    
    passed, failed = 0, 0
    
    # TC-REG-01: 模块总数
    print("\n[TC-REG-01] 模块总数为47")
    try:
        assert get_module_count() == 47
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-REG-02: 模块信息查询
    print("\n[TC-REG-02] 模块信息查询")
    try:
        info = get_module_info("ad-ecc-01")
        assert info is not None
        assert info["name"] == "情境解析模块"
        assert info["zone"] == "核心认知"
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-REG-03: 注册与状态管理
    print("\n[TC-REG-03] 注册与状态管理")
    try:
        registry = ModuleRegistry()
        registry.register("ad-ecc-01", "instance_01")
        registry.register("ad-ecc-03", "instance_03")
        assert registry.get_module_count() == 2
        assert registry.get("ad-ecc-01") == "instance_01"
        registry.set_status("ad-ecc-01", "DEGRADED")
        assert registry.get_status("ad-ecc-01") == "DEGRADED"
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-REG-04: 依赖校验
    print("\n[TC-REG-04] 依赖校验")
    try:
        registry = ModuleRegistry()
        registry.register("ad-ecc-01", "inst_01")
        registry.register("ad-ecc-03", "inst_03", depends_on=["ad-ecc-01", "ad-ecc-99"])
        missing = registry.check_dependencies()
        assert len(missing) == 1
        assert "ad-ecc-99" in missing[0]
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    print("\n" + "=" * 60)
    print(f"测试结果: {passed} PASS, {failed} FAIL")
    print("=" * 60)