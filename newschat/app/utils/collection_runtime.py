"""采集运行辅助：用系统文件锁防止重叠，按数据库独立保存上次完成时间。"""
from __future__ import annotations

import errno
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.utils.news_data import valid_utc, write_json

logger = logging.getLogger(__name__)


def state_path(database: Path) -> Path:
    """输入数据库路径，返回同目录的调度状态文件，不与其他数据模式共用状态。"""
    return database.with_suffix(".scheduler_state.json")


def last_completed(database: Path) -> datetime | None:
    """输入数据库路径，返回可靠的 UTC 完成时间；缺失或损坏状态按无记录处理。"""
    path = state_path(database)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        value = payload.get("last_completed_at") if isinstance(payload, dict) else None
        if not valid_utc(value):
            raise ValueError("last_completed_at 格式错误")
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("读取采集调度状态失败，将参考数据库采集日志：%s", exc)
        return None


def record_completed(database: Path, timestamp: str, mode: str) -> None:
    """输入已完成的采集结果和时间，原子写盘；全源失败或正在执行不计为完成。"""
    if mode not in {"real", "partial"} or not valid_utc(timestamp):
        raise ValueError("只允许保存真实或部分成功的采集完成时间")
    write_json(state_path(database), {"schema_version": 1, "last_completed_at": timestamp, "mode": mode})


@contextmanager
def collection_lock(database: Path) -> Iterator[bool]:
    """输入数据库路径，非阻塞获取跨进程互斥锁；进程结束由系统释放，锁文件不删除。"""
    path = database.with_suffix(".collection.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        # Windows 的字节范围锁需要至少一个字节，文件位置始终指向第一个字节。
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
        try:
            yield acquired
        finally:
            if acquired:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
