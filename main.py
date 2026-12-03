"""AstrBot 插件：自动同意 QQ 官方机器人的所有入群申请。

原理说明：

QQ 开放平台为群管理场景提供了 ``GROUP_JOIN_REQUEST`` 事件
（Intent 位为 GROUP_MEMBER_EVENT, 即 ``1 << 24``）以及入群审批接口：

    POST /v2/groups/{group_openid}/approval_join_request/{member_openid}
    Body: {"op": "approve", "join_request_id": "..."}

但 AstrBot 内置的 qq_official 适配器基于 qq-botpy，默认订阅的 intents
（public_messages / public_guild_messages / interaction 等）并不包含
``1 << 24`` 这一位，也没有为该事件注册解析器与回调。因此本插件会：

1. 为 botpy 的 ``ConnectionState`` 注册 ``parse_group_join_request`` 解析器
   （与 AstrBot 自身对消息事件的补丁方式一致）；
2. 为 qq_official 适配器的 websocket 客户端补上 ``1 << 24`` 订阅位；
3. 若 websocket 已建立，则按配置强制以新 intents 重新 Identify；
4. 收到入群申请事件后，调用官方审批接口自动 ``approve``。

前置条件（QQ 平台侧，缺一不可）：
- 机器人必须拥有目标群的「群管理员」身份，否则既收不到事件也无法审批；
- 机器人所在的应用需已开通群管理相关能力（加群审批接口权限）。

Copyright (C) 2026 xynidc <https://github.com/xynidc>

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE.  See the GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License along
with this program.  If not, see <https://www.gnu.org/licenses/>.
"""

import asyncio
import types
from typing import Any, Optional

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star, register

try:
    from botpy.connection import ConnectionState
    from botpy.http import Route
except ImportError:  # pragma: no cover - botpy 是 AstrBot 核心依赖，正常不会缺失
    ConnectionState = None
    Route = None

# QQ 开放平台 GROUP_MEMBER_EVENT 订阅位（GROUP_JOIN_REQUEST 等群成员事件）
GROUP_MEMBER_EVENT_INTENT = 1 << 24

PARSER_KEY = "group_join_request"
LOG_PREFIX = "[auto_approve_join]"


def _ensure_connection_state_parser() -> bool:
    """在 botpy ConnectionState 上注册入群申请事件解析器（幂等）。"""
    if ConnectionState is None:
        return False
    if hasattr(ConnectionState, f"parse_{PARSER_KEY}"):
        return True

    def parse_group_join_request(self, payload: dict) -> None:
        """将 QQ 下发的 GROUP_JOIN_REQUEST 事件体交给已注册的回调。"""
        self._dispatch(PARSER_KEY, payload.get("d", {}) or {})

    setattr(ConnectionState, f"parse_{PARSER_KEY}", parse_group_join_request)
    logger.info("%s 已注册 botpy %s 事件解析器", LOG_PREFIX, PARSER_KEY)
    return True


@register(
    "astrbot_plugin_auto_approve_join",
    "xynidc",
    "自动同意 QQ 官方机器人（qq_official 渠道）的所有入群申请",
    "1.2.0",
    "https://github.com/xynidc/astrbot_plugin_auto_approve_join",
)
class AutoApproveJoinPlugin(Star):
    def __init__(self, context: Context, config: Optional[AstrBotConfig] = None):
        # 不向 Star 基类传递 config，以兼容旧版 AstrBot 的构造签名
        super().__init__(context)
        self.config: dict = config or {}
        self._handler_clients: list = []
        self._reconnected_clients: set = set()

    async def initialize(self):
        if ConnectionState is None or Route is None:
            logger.error("%s 缺少 botpy 依赖，插件无法工作", LOG_PREFIX)
            return
        if not _ensure_connection_state_parser():
            logger.error("%s 无法修补 botpy ConnectionState", LOG_PREFIX)
            return
        await self._apply_patches("initialize")

    @filter.on_platform_loaded()
    async def on_platforms_loaded(self):
        """平台加载完成后再次应用补丁，覆盖插件先于平台加载的时序。"""
        await self._apply_patches("on_platform_loaded")

    async def terminate(self):
        """插件被禁用/重载时，摘除挂在适配器客户端上的回调。"""
        for client in self._handler_clients:
            try:
                if getattr(client, "on_group_join_request", None) is not None:
                    del client.on_group_join_request
            except Exception:
                pass
        self._handler_clients.clear()
        self._reconnected_clients.clear()
        logger.info("%s 插件已卸载，回调已移除", LOG_PREFIX)

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    def _get_qq_official_adapters(self) -> list:
        """从平台管理器中找出所有 qq_official（WebSocket 模式）适配器实例。"""
        platform_manager = getattr(self.context, "platform_manager", None)
        if platform_manager is None:
            return []
        insts = getattr(platform_manager, "platform_insts", None)
        if insts is None and hasattr(platform_manager, "get_insts"):
            try:
                insts = platform_manager.get_insts()
            except Exception:
                insts = None
        adapters = []
        for inst in insts or []:
            name = None
            try:
                name = getattr(inst.meta(), "name", None)
            except Exception:
                name = None
            if name is None:
                name = getattr(inst, "adapter_name", None) or type(inst).__name__
            if name == "qq_official":
                adapters.append(inst)
        return adapters

    async def _apply_patches(self, phase: str):
        if not self.config.get("enabled", True):
            logger.info("%s 插件已禁用（enabled=false），跳过（%s）", LOG_PREFIX, phase)
            return
        adapters = self._get_qq_official_adapters()
        if not adapters:
            logger.info("%s 未发现 qq_official 适配器实例（%s）", LOG_PREFIX, phase)
            return
        for adapter in adapters:
            try:
                await self._patch_adapter(adapter)
            except Exception:
                logger.exception("%s 修补适配器 %s 失败", LOG_PREFIX, type(adapter).__name__)

    async def _patch_adapter(self, adapter):
        client = getattr(adapter, "client", None)
        if client is None:
            logger.warning(
                "%s 适配器 %s 不是 WebSocket 模式（无 botpy client），暂不支持，"
                "请使用「QQ 官方机器人」WebSocket 接入方式",
                LOG_PREFIX,
                type(adapter).__name__,
            )
            return

        # 1) 现有连接的解析器表（botpy 在建连时快照了 parse_* 方法表）
        connection = getattr(client, "_connection", None)
        state = getattr(connection, "state", None) if connection is not None else None
        parsers = getattr(state, "parsers", None)
        if state is not None and isinstance(parsers, dict):
            parsers.setdefault(
                PARSER_KEY,
                types.MethodType(getattr(ConnectionState, f"parse_{PARSER_KEY}"), state),
            )

        # 2) 挂载事件回调（botpy 按 on_<事件名> 查找客户端方法）
        client.on_group_join_request = self._make_handler(adapter)
        if client not in self._handler_clients:
            self._handler_clients.append(client)

        # 3) 补订阅位
        need_reconnect = False
        current_intents = getattr(client, "intents", 0) or 0
        if not current_intents & GROUP_MEMBER_EVENT_INTENT:
            client.intents = current_intents | GROUP_MEMBER_EVENT_INTENT
            need_reconnect = True
            logger.info(
                "%s 已为适配器补订阅 GROUP_MEMBER_EVENT(1<<24)，当前 intents=0x%x",
                LOG_PREFIX,
                client.intents,
            )

        # 4) 尚未建连的会话直接携带新 intents
        if connection is not None:
            for session in list(getattr(connection, "_session_list", None) or []):
                session["intent"] = client.intents

        # 5) 已建连的会话：以新 intents 重新 Identify
        if (
            need_reconnect
            and self.config.get("force_reconnect", True)
            and id(client) not in self._reconnected_clients
        ):
            self._reconnected_clients.add(id(client))
            await self._force_reidentify(client)

    async def _force_reidentify(self, client):
        """关闭现有 websocket 会话，使其以新的 intents 重新鉴权。

        botpy 的会话循环会在连接关闭后自动用同一 session 重连；
        这里清空 session_id，促使 botpy 走 Identify（携带 intents）而非 Resume。
        """
        websockets = list(getattr(client, "_active_websockets", None) or [])
        if not websockets:
            logger.info("%s 当前无活跃 WebSocket 连接，新连接将自动携带订阅", LOG_PREFIX)
            return
        logger.info("%s 正在重连 %d 个 WebSocket 会话以应用新订阅位...", LOG_PREFIX, len(websockets))
        for ws in websockets:
            try:
                session = getattr(ws, "_session", None)
                if session is not None:
                    session["intent"] = client.intents
                    session["session_id"] = ""
                    session["last_seq"] = 0
                    ws._can_reconnect = True
                    await ws.close()  # 触发 on_closed -> 重新入队会话 -> 重新 Identify
                    ws._can_reconnect = True
            except Exception:
                logger.warning(
                    "%s 重连会话失败，若收不到入群申请事件请重启 AstrBot",
                    LOG_PREFIX,
                    exc_info=True,
                )
        logger.info("%s WebSocket 重连指令已发出", LOG_PREFIX)

    def _make_handler(self, adapter):
        async def on_group_join_request(data: dict):
            try:
                await self._handle_join_request(adapter, data or {})
            except Exception:
                logger.exception("%s 处理入群申请事件异常", LOG_PREFIX)

        return on_group_join_request

    @staticmethod
    def _build_umo(adapter, group_openid: str) -> str:
        """构造会话来源 UMO（platform_name:GroupMessage:群OpenID）。"""
        platform_name = "qq_official"
        try:
            meta = adapter.meta()
            platform_name = getattr(meta, "id", None) or getattr(meta, "name", None) or platform_name
        except Exception:
            pass
        return f"{platform_name}:GroupMessage:{group_openid}"

    def _group_allowed(self, group_openid: str, umo: str) -> bool:
        def _norm(items) -> list:
            return [str(i).strip().upper() for i in (items or []) if str(i).strip()]

        umo = (umo or "").strip().upper()
        group_openid = (group_openid or "").strip().upper()

        for entry in _norm(self.config.get("group_blacklist")):
            # 条目含 ":" 视为 UMO，否则视为群 OpenID
            if (":" in entry and entry == umo) or (":" not in entry and entry == group_openid):
                return False

        whitelist = _norm(self.config.get("group_whitelist"))
        if not whitelist:
            return True
        for entry in whitelist:
            if (":" in entry and entry == umo) or (":" not in entry and entry == group_openid):
                return True
        return False

    async def _handle_join_request(self, adapter, data: dict):
        if not self.config.get("enabled", True):
            return

        group_openid = str(data.get("group_openid") or "").strip()
        member_openid = str(data.get("member_openid") or "").strip()
        join_request_id = str(data.get("join_request_id") or "").strip()
        username = str(data.get("username") or member_openid or "-")

        if not group_openid or not member_openid:
            logger.warning("%s 收到字段不完整的入群申请事件: %s", LOG_PREFIX, data)
            return

        umo = self._build_umo(adapter, group_openid)

        if data.get("auto_approved"):
            logger.info(
                "%s 用户 %s 在群 %s 的申请已由平台自动审批策略通过，无需处理",
                LOG_PREFIX,
                username,
                group_openid,
            )
            return

        if not self._group_allowed(group_openid, umo):
            logger.info(
                "%s 会话来源 %s 不在生效范围（黑白名单），忽略 %s 的申请",
                LOG_PREFIX,
                umo,
                username,
            )
            return

        delay = self.config.get("delay_seconds", 0) or 0
        try:
            delay = min(max(int(delay), 0), 300)
        except (TypeError, ValueError):
            delay = 0
        if delay > 0:
            logger.info("%s 等待 %d 秒后审批 %s 在会话 %s 的申请", LOG_PREFIX, delay, username, umo)
            await asyncio.sleep(delay)

        ok, detail = await self._approve(adapter, group_openid, member_openid, join_request_id)
        if ok:
            logger.info(
                "%s 已自动同意入群申请：会话=%s 用户=%s(%s)",
                LOG_PREFIX,
                umo,
                username,
                member_openid,
            )
        else:
            logger.error(
                "%s 自动同意入群申请失败：会话=%s 用户=%s(%s) 原因=%s",
                LOG_PREFIX,
                umo,
                username,
                member_openid,
                detail,
            )

    async def _approve(self, adapter, group_openid: str, member_openid: str, join_request_id: str):
        """调用官方入群审批接口，返回 (是否成功, 详情)。"""
        client = getattr(adapter, "client", None)
        if client is None or Route is None:
            return False, "适配器不可用"
        payload: dict[str, Any] = {"op": "approve"}
        if join_request_id:
            payload["join_request_id"] = join_request_id
        route = Route("POST", f"/v2/groups/{group_openid}/approval_join_request/{member_openid}")
        try:
            # client.http 会自动管理 access_token 的获取与刷新
            result = await client.http.request(route, json=payload)
            return True, result
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
