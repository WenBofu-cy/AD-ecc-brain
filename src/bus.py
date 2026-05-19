#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MemoryBus / CerebellumBus 全局消息总线（ECC 专用适配层）
与 AD-mlnf-mem 的总线协议完全兼容，仅做 ECC 内部消息路由
"""

from collections import defaultdict
from typing import Any, Callable, Dict, List


class MessageBus:
    """全局记忆总线（MemoryBus）的 ECC 本地代理"""
    def __init__(self, name: str):
        self.name = name
        self._subscribers: Dict[str, List[Callable]] = defaultdict(list)

    def subscribe(self, topic: str, callback: Callable):
        self._subscribers[topic].append(callback)

    def publish(self, topic: str, message: Any):
        for cb in self._subscribers.get(topic, []):
            cb(message)

    def request(self, topic: str, request_data: Any) -> Any:
        """同步请求接口（实际工程中应通过回调返回值实现）"""
        # 这里只是模拟，真实对接记忆中枢时需要异步回调
        return None


# 全局单例
memory_bus = MessageBus("MemoryBus")
cerebellum_bus = MessageBus("CerebellumBus")