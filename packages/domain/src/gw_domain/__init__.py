"""纯领域逻辑：定价、金额、额度窗口、账务分录。

本包禁止任何 IO（import-linter 强制），同一份代码同时运行在
LiteLLM 进程内（预扣估算）与 portal_worker（最终结算）中。
"""
