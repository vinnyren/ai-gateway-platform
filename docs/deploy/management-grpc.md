# 门户管理 gRPC

门户管理 API 与 gRPC 使用同一套身份、角色和审计检查。gRPC 服务是独立进程，需要和门户 API 一致的发行版、数据库、身份提供商及网关配置。应用内部按固定方法调用门户业务接口，不接受客户端指定的 HTTP 路径或主机。

## 启动和核对

在已有门户部署环境中执行 `python -m portal_api.grpc_server`。默认只在回环地址 127.0.0.1 的 50051 端口监听。需要其他地址时配置以下环境变量。

| 变量 | 含义 |
| --- | --- |
| PORTAL_GRPC_HOST | 监听 IP。非回环地址强制启用 TLS |
| PORTAL_GRPC_PORT | 监听端口 |
| PORTAL_GRPC_CERT / PORTAL_GRPC_KEY | 同时设置证书链和私钥的 PEM 文件路径 |
| PORTAL_GRPC_PROBE | 在门户 HTTP 服务配置 gRPC 的主机名与端口。127.0.0.1 和 [::1] 用明文，其他地址按系统根证书检查 TLS。若回环启用了 TLS，请使用证书覆盖的域名 |

进入“网关 → 管理接口”，可核对服务名与版本，下载门户 OpenAPI 文档和 management.proto。探测仅调用 Check，无需登录令牌，不会读取或改动业务数据。实际权限、数据库状态需通过业务方法验证。监听端口应只对受信任的管理网络开放。

## 接入

使用下载的协议生成客户端，调用服务 `portal.management.v1.Management`。除 Check 外每次调用在 `authorization` 元数据中传入 `Bearer` 加空格和门户访问令牌。鉴权失败返回 UNAUTHENTICATED，权限不足返回 PERMISSION_DENIED。可使用响应尾部的 x-request-id 追查请求。

- ListChannels 查询渠道。SetChannelWeight 调整单个渠道的权重，必须填写变更原因，真实投影状态在渠道页核对。
- ListPriceBooks 查询已发布版本。Quote 按模型或渠道试算，版本号 0 表示当前版。缺省金额字段表示未返回，不能当作零成本。
- ListStaff 分页检索员工账号，默认每页 20 行。
- GetBalance 和 ListLedger 按组织查询余额、账务明细。金额单位均为微元。账务明细可用上一页最后一行的 entry_id 向前翻页。

## 维护协议

开发时修改 `apps/portal_api/src/portal_api/management.proto` 后，用安装了 grpcio-tools 的环境在仓库根目录重新生成描述符。

```sh
python -m grpc_tools.protoc -Iapps/portal_api/src \
  --descriptor_set_out=apps/portal_api/src/portal_api/management.pb \
  apps/portal_api/src/portal_api/management.proto
```

本地验证运行 `python -m pytest apps/portal_api/tests/test_grpc_management.py`，需独立测试 PostgreSQL。测试通过真实回环 RPC，与同一测试库的 HTTP 结果比对，并验证未授权、跨身份和只读写入拒绝。
