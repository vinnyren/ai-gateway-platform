# 枢衡 v1.9 身份域隔离联调

2026-12-20，macOS 本机。使用两套独立的 Keycloak 26.8.2 JVM、UnboundID LDAP SDK 7.0.3 内存目录、SCIM Gateway 6.3.2 的 Loki 插件、PostgreSQL 18.4、新建的门户库和 Chrome。账号、口令、动态码种子及证书均临时生成。没有使用企业账号或真实个人资料。

## 验证结果

| 项目 | 操作与观察 | 尚需外部验证 |
| --- | --- | --- |
| IAM-02 认证中心 | Chrome 走授权码和 PKCE。员工错误动态码被拒，正确登录收到 `pwd` 和 `otp`，客户登录没有平台角色。LDAP 用户通过只读联邦首次绑定动态码时令牌仅含 `pwd`，门户返回 403。点击“重新验证登录”后主体与联邦用户一致，无平台角色。 | 企业 SAML 代理的多因素声明、客户实际目录和租户策略。 |
| IAM-07 实名与目录 | 员工页经 Keycloak 只读服务账号读取联邦用户。通过 HTTPS 读取 SCIM 用户、预览后在源端改名，旧确认返回冲突。再次读取建档，签发一枚测试令牌。源端改为离职，预览显示回收一枚，确认后旧门户会话返回 401。读取不存在的用户会禁用预览并留失败审计。 | 外部实名服务、真实网关密钥删除、企业目录批量变更。这里只覆盖逐人增量，令牌管理接口使用仓库的 FakeLiteLLM。 |
| IAM-09 会话设备 | 设备抽屉显示当前身份域和认证状态。点击信任、撤销、远程下线，目标会话下次访问返回 401。另在 Keycloak 管理端注销员工，门户收到签名注销事件，原令牌返回 401，其他员工仍为 200。 | 客户身份源、反向代理的回调可达性及其他业务系统的退出。门户远程下线只撤销门户会话。 |
| IAM-10 JWT 与应急 | 先登记两名主域管理员，停用主员工域后新登录返回 400。独立进程的备用域完成两次密码与动态码认证。申请前、自己批准、复核人的业务访问均为 403。另一人批准后申请人读取账号列表为 200，终止后恢复 403。再次申请并批准后，从备用身份源注销复核人，申请人的业务访问也恢复为 403。最后重新启用主域。 | 生产容灾、硬件认证器和真实故障切换。两套进程在同一台机器上。到期撤权通过数据库测试推进到期时间验证，未等待十分钟。 |

## 复跑

在干净的临时工作树准备仓库 Python 和前端依赖、Chrome、Node 26、npm、Helm 3、OpenSSL 3、JDK 和 PostgreSQL 的 `initdb`、`postgres`。本次 Keycloak 使用 JDK 27。准备 Maven Central 的两个原始制品。脚本会临时从 npm 安装 SCIM 服务，需可用的 npm 源。该测试包的部分间接依赖有弃用提示，不进入门户运行依赖。端口 38132、38135、38139、38141、38143、38144、38153、38154 须空闲。

```bash
export KEYCLOAK_ZIP=/absolute/path/keycloak-quarkus-dist-26.8.2.zip
export LDAP_SDK_JAR=/absolute/path/unboundid-ldapsdk-7.0.3.jar
bash tools/e2e/iam/run.sh
```

[联调入口](../../tools/e2e/iam/run.sh) 渲染仓库 Helm 模板，建立只监听回环地址的服务，启动 [门户和联邦配置](../../tools/e2e/iam/lab.py)，执行 [Chrome 操作和 HTTP 断言](../../apps/portal_web/e2e/iam21.mjs)，退出时清理服务和临时目录。Keycloak 使用开发模式，测试浏览器接受本次自签名证书，服务端使用临时 CA 验证 HTTPS。LDAP、门户和回调在回环上使用明文，仅供隔离环境。测试库使用本机信任认证，限单用户隔离机器。

本次从空目录执行脚本退出码为 0。Vite 构建、vue-tsc、变更文件 Ruff 检查、七个应用和测试文件的 mypy 检查及 Helm 模板检查均通过。Vite 提示部分前端文件超过 500 kB。

后端回归共 24 项，包括过期、身份域隔离、注销重放、通知早于首次访问、错误受众、目录并发修改和网关失败重试。在已有本地测试库的环境中运行以下命令，数据库用户需有建库权限。

```bash
PORTAL_TEST_ADMIN_URL=postgresql://postgres@127.0.0.1:38142/postgres PORTAL_REQUIRE_DB=1 \
  .venv/bin/python -m pytest -q apps/portal_api/tests/test_{identity_sessions,directory_delta,offboarding,openapi,behavior,identity_review,identity_rotation}.py
```

## 上线配置与操作

- 新建员工域的密码和动态码步骤各自标记成功的认证方法。存量域需在 Keycloak 核对 AMR 映射、令牌和登录流程，再启用 Helm 的 `portal.oidc.requireStaffMfa`。默认关闭此附加校验，避免存量身份源缺少声明时无法登录。不得给未经过二次认证的登录统一添加 MFA 标记。
- 通过 `portal.oidc.backchannelLogoutUrl` 填写身份源可达的 HTTPS 地址，路径为 `/api/v1/oidc/backchannel-logout`。存量域和备用域要在客户端单独设置，启用会话 ID。只接收带签名、门户客户端受众、注销事件、`sub`、`sid`、`jti` 和最近五分钟签发时间的通知。相同会话重复通知只记一次 `session.idp_logout`。不支持缺少会话标识的全用户广播。
- 通过部署配置提供 `PORTAL_SCIM_URL`、`PORTAL_SCIM_TOKEN` 和可选的 `PORTAL_SCIM_CA_FILE`。令牌由密钥管理系统提供。员工页选择 SCIM 后填源端用户 ID，登录主体来自 `externalId`，序号来自 `meta.lastModified`。LDAP 选择已联邦的员工身份源，填写对应 Keycloak 用户 ID 和目录序号。选择“清空并转为手工补录”后须重新预览，审计记录区分手工与目录核验。故障可按 `employee.directory_read_failed` 排查。
- 备用域需单独配置 HTTPS 签发者、JWKS 和至少两名一对一预登记管理员，部署配置项为 `PORTAL_RECOVERY_ISSUER`、`PORTAL_RECOVERY_JWKS_URL`、`PORTAL_RECOVERY_ACCOUNTS`。使用受管配置提供映射。应急入口仅在需要演练或处置故障时启用，主域恢复后主动终止申请。实际有效期取申请、复核两方令牌及十分钟上限中的最早值。
