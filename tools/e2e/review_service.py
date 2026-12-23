"""Run the same local review service on a separate test listener."""

import os

import uvicorn

from gateway_ext.local_review import app

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["E2E_REVIEW_PORT"]), access_log=False)
