# astrbot_plugin_auto_approve_join

自动同意 QQ 官方机器人（AstrBot「QQ 官方机器人」渠道 / `qq_official`，WebSocket 模式）收到的**所有入群申请**。

## 工作原理

QQ 开放平台提供了群管理场景的 `GROUP_JOIN_REQUEST` 事件（Intent 位 `GROUP_MEMBER_EVENT`，即 `1 << 24`）与审批接口：

```
POST /v2/groups/{group_openid}/approval_join_request/{member_openid}
{"op": "approve", "join_request_id": "..."}
```

AstrBot 内置的 `qq_official` 适配器默认**没有订阅** `1 << 24` 这一位，也没有该事件的解析器。本插件在运行时为适配器补齐订阅位、注册解析器并挂载回调，收到申请后立即调用官方接口自动同意。

## 前置条件（重要）

1. **机器人必须是群管理员**：QQ 平台规定，只有机器人拥有群管理员身份时才会下发 `GROUP_JOIN_REQUEST` 事件，审批接口同样要求管理员身份。
2. 机器人应用需已开通群管理（加群审批）相关接口权限。
3. 使用「QQ 官方机器人」渠道的 **WebSocket 接入方式**（Webhook 模式暂不支持）。

## 安装

将本目录放入 AstrBot 的 `data/plugins/` 下（或通过「插件市场 → 从仓库安装」导入本地路径），然后在 WebUI 中启用插件并**重启 AstrBot**（重启可确保 websocket 以新的订阅位鉴权；插件运行中加载时默认也会自动重连一次）。

## 配置项

| 配置 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `enabled` | bool | `true` | 总开关 |
| `delay_seconds` | int | `0` | 收到申请后延迟多少秒再同意（0-300） |
| `group_whitelist` | list | `[]` | 会话来源 UMO 白名单，留空表示对所有会话生效 |
| `group_blacklist` | list | `[]` | 会话来源 UMO 黑名单，命中则忽略 |
| `force_reconnect` | bool | `true` | 插件加载时若 WS 已连接，自动重连一次以应用新订阅位 |

## 许可证

本项目基于 [AGPL-3.0](LICENSE) 许可证发布（Copyright (C) 2026 xynidc <https://github.com/xynidc>）。

这意味着：

- 任何人可以自由使用、修改、分发本插件，但**分发修改版时必须以 AGPL-3.0 开源**，并保留原作者版权声明（网络服务提供同样适用，详见许可证第 13 条）；
- 如需商业闭源授权或去除署名，请联系 [xynidc](https://github.com/xynidc) 单独协商。

## 聊天指令（仅管理员）

由于 QQ 官方平台没有"获取机器人所在群列表"的接口，插件会自动记录见过的群（每条入群申请、每次群内@），然后用指令按序号选择，无需手打 UMO：

| 指令 | 说明 |
| --- | --- |
| `/审批群列表` | 列出已记录的群（带序号，即会话来源 UMO） |
| `/审批白名单 添加 <序号>` | 把序号对应的群加入白名单 |
| `/审批白名单 删除 <序号\|UMO\|群OpenID>` | 从白名单移除 |
| `/审批白名单 查看` / `/审批白名单 清空` | 查看 / 清空白名单 |
| `/审批黑名单 ...` | 黑名单同上 |

> 目标也可以直接给完整 UMO 或群 OpenID。白/黑名单修改即时生效并写回插件配置（WebUI 配置页同步可见）。
>
> WebUI 配置页的白/黑名单使用 `_special: "umo"` 会话来源选择器（AstrBot v4.0.0+ 支持），可以直接在面板上点选会话；旧版本则显示为普通列表，可手填 UMO 或群 OpenID，也可用上面的聊天指令管理。

## 常见问题

- **收不到入群申请事件**：机器人不是群管理员；或插件加载早于 WS 重连导致订阅未生效（重启 AstrBot 即可）。
- **审批接口报错**：检查机器人管理员身份与接口权限；注意审批接口限频 60 次/分钟。
- **如何获取会话来源 UMO**：格式为 `平台ID:GroupMessage:群OpenID`（如 `qq_official:GroupMessage:30584554AA2BF4E72BD3B8F27A70339D`）。收到入群申请时本插件会在日志中打印完整 UMO，直接复制到白/黑名单即可。白/黑名单条目也兼容直接填群 OpenID（不含冒号时按 OpenID 匹配）。
