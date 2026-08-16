"""weather 工具（mock）：固定城市天气表，结果确定性。"""

from __future__ import annotations

from typing import ClassVar

from app.tools.base import Tool, ToolContext, ToolResult

_CITY_WEATHER = {
    "北京": {"weather": "晴", "temperature": 25, "wind": "北风 2 级", "humidity": "30%"},
    "上海": {"weather": "多云", "temperature": 27, "wind": "东南风 3 级", "humidity": "65%"},
    "深圳": {"weather": "阵雨", "temperature": 29, "wind": "南风 3 级", "humidity": "80%"},
    "杭州": {"weather": "阴", "temperature": 24, "wind": "东风 2 级", "humidity": "70%"},
    "广州": {"weather": "雷阵雨", "temperature": 30, "wind": "南风 4 级", "humidity": "85%"},
}


class WeatherTool(Tool):
    name = "weather"
    description = (
        "查询城市当前天气（mock 数据）。支持：北京、上海、深圳、杭州、广州。"
        "用户询问天气时使用。"
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {"city": {"type": "string", "description": "城市名，如 北京"}},
        "required": ["city"],
    }

    def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        city = str(args.get("city", "")).strip()
        info = _CITY_WEATHER.get(city)
        if info is None:
            return ToolResult.failure(
                f"暂无 {city!r} 的天气数据，支持：{'、'.join(_CITY_WEATHER)}"
            )
        return ToolResult.success({"city": city, **info})
