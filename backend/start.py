"""云端启动入口：读取 PORT 环境变量并绑定 0.0.0.0。

本地开发仍可用 `uvicorn app.main:app --port 8021`，
部署到托管环境时由平台注入 PORT，这里统一收口。
"""
import os

import uvicorn

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8021"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, log_level="warning")
