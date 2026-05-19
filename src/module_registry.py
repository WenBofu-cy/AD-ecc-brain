#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块注册表：管理所有 ECC 模块实例，支持按编号获取
"""

from typing import Dict, Any


class ModuleRegistry:
    def __init__(self):
        self._modules: Dict[str, Any] = {}

    def register(self, module_id: str, instance: Any):
        self._modules[module_id] = instance

    def get(self, module_id: str) -> Any:
        return self._modules.get(module_id)


# 全局注册表
ecc_registry = ModuleRegistry()