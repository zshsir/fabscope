"""pytest 夹具：把数据库指向临时文件，避免污染开发库。

注意 DATABASE_URL 必须在导入 app 之前设置，db.py 在模块加载时读取它。
另外这里直接调用 ensure_data()：TestClient 不进入 with 语句时不会触发
lifespan，表不会被创建，接口会报 "no such table"。
"""
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.gettempdir()) / "fabscope_test.db"
if _TMP.exists():
    _TMP.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}"

from app.seed import ensure_data  # noqa: E402

ensure_data()
