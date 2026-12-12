-- 门户库与 LiteLLM 库同集群、不同 database（方案 2.2）
CREATE DATABASE portal;
-- Langfuse 的事务库（其分析数据在 ClickHouse 的 langfuse 库）
CREATE DATABASE langfuse;
