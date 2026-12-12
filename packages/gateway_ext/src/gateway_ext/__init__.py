"""LiteLLM 进程内插件。

热路径约束：只访问 Valkey 与进程内缓存，禁止数据库访问（import-linter 强制）。
"""

from gateway_ext.license_guard import assert_no_enterprise_license

assert_no_enterprise_license()
