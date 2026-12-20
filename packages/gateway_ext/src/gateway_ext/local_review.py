"""隔离的中文文本审核服务。只在回环监听，不访问外部接口，不回显或记录正文。"""

import os
import re
import unicodedata

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from gw_contracts.moderation import Stage

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=524288)
    stage: Stage


# 除了固定姓名字段，再检测中文自我介绍、员工编号，以及仅适用于输出的内部标识。
ENTITY = re.compile(r"(?:我叫|我的名字是|经办人为)[\u4e00-\u9fff]{2,4}(?:[，。！？,!.?]|$)")
EMPLOYEE = re.compile(r"工号[:：]?[a-z]{2}\d{6}(?!\d)", re.I)
PRIVATE = re.compile(r"(?:内部|机密)(?:草案|文件|资料)")


@app.post("/review")
def review(body: Review) -> dict[str, bool]:
    text = re.sub(r"[\s\u200b\ufeff]", "", unicodedata.normalize("NFKC", body.text))
    return {
        "blocked": bool(
            ENTITY.search(text)
            or EMPLOYEE.search(text)
            or (body.stage == Stage.OUTPUT and PRIVATE.search(text))
        )
    }


if __name__ == "__main__":
    uvicorn.run(
        app, host="127.0.0.1", port=int(os.environ.get("REVIEW_PORT", "9550")), access_log=False
    )
