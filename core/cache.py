"""libs/core/cache.py — 确定性内容寻址文件缓存（仅依赖标准库与 libs.core）。

用于缓存跨步骤/跨运行可复用的确定性产物（如抽帧、转写、探测或抓取结果），
支持按磁盘容量上限自动淘汰最旧条目。
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import tempfile
import time
from collections.abc import Callable
from typing import Any

from libs.core.errors import InputInvalidError
from libs.core.io import read_json, write_json


def cache_key(namespace: str, payload: Any) -> str:
    """根据命名空间与确定性入参生成内容寻址键 ``cache_<16hex>``。

    输入：``namespace`` 非空字符串；``payload`` 为可 JSON 序列化的任意对象（键按字典序规范化）。
    输出：稳定字符串键 ``cache_<16hex>``。
    副作用：无（纯计算）。
    失败：``namespace`` 为空或 ``payload`` 无法序列化时抛出 ``InputInvalidError``。
    """
    ns = str(namespace or "").strip()
    if not ns:
        raise InputInvalidError("namespace must not be empty")
    try:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise InputInvalidError(f"cache payload is not JSON-serializable: {exc}") from exc
    digest = hashlib.sha256(f"{ns}:{canonical}".encode("utf-8")).hexdigest()[:16]
    return f"cache_{digest}"


class ContentCache:
    """基于本地目录的内容寻址产物缓存（原子写入 + 按容量淘汰）。

    依赖：仅标准库。
    副作用：在调用方指定的 ``root`` 目录内读写缓存文件与元数据。
    """

    def __init__(self, root: pathlib.Path | str, *, max_total_bytes: int | None = None) -> None:
        if max_total_bytes is not None and max_total_bytes < 0:
            raise InputInvalidError("max_total_bytes must be >= 0")
        self.root = pathlib.Path(root).expanduser().resolve()
        self.max_total_bytes = max_total_bytes

    def _entry_dir(self, key: str) -> pathlib.Path:
        clean = str(key or "").strip()
        if not clean or "/" in clean or "\\" in clean or ".." in clean:
            raise InputInvalidError(f"invalid cache key: {key!r}")
        return self.root / clean

    def get(self, key: str) -> dict[str, Any] | None:
        """查询缓存条目；未命中或底层产物缺失时返回 ``None``。

        副作用：命中时更新元数据中的 ``last_access_ts``（用于 LRU 淘汰）。
        """
        edir = self._entry_dir(key)
        meta_path = edir / "meta.json"
        if not meta_path.is_file():
            return None
        try:
            meta = read_json(meta_path)
        except InputInvalidError:
            return None
        artifact_name = str(meta.get("artifact_name") or "")
        artifact_path = edir / artifact_name if artifact_name else None
        if artifact_path is None or not artifact_path.is_file():
            return None
        meta["last_access_ts"] = time.time()
        try:
            write_json(meta_path, meta)
        except OSError:
            pass
        return {
            "key": key,
            "path": str(artifact_path),
            "size_bytes": int(artifact_path.stat().st_size),
            "metadata": dict(meta.get("metadata") or {}),
            "created_ts": float(meta.get("created_ts") or 0.0),
        }

    def put(
        self,
        key: str,
        source_path: pathlib.Path | str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """将已有文件原子写入缓存，并在超出 ``max_total_bytes`` 时淘汰最久未访问条目。

        输入：``key`` 为缓存键；``source_path`` 为待存入文件路径；``metadata`` 可选附加信息。
        输出：缓存记录字典（含 ``key``、``path``、``size_bytes``、``metadata``）。
        副作用：在 ``root/<key>/`` 写入产物副本和 ``meta.json``；可能删除旧条目。
        失败：``source_path`` 不存在或不是文件时抛出 ``InputInvalidError``。
        """
        src = pathlib.Path(source_path).expanduser().resolve()
        if not src.is_file():
            raise InputInvalidError(f"cache source file not found: {src}")
        return self._put_artifact(key, src.name, lambda path: shutil.copyfile(src, path), metadata)

    def put_bytes(
        self, key: str, data: bytes, *, metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """直接缓存字节，返回与 ``put()`` 相同的记录。"""
        if not isinstance(data, bytes):
            raise InputInvalidError("cache data must be bytes")
        return self._put_artifact(key, "content", lambda path: path.write_bytes(data), metadata)

    def put_json(
        self, key: str, data: Any, *, metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """将可序列化的数据存为 UTF-8 JSON，返回与 ``put()`` 相同的记录。"""
        try:
            payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise InputInvalidError(f"cache data is not JSON-serializable: {exc}") from exc
        return self.put_bytes(key, payload, metadata=metadata)

    def get_bytes(self, key: str) -> bytes | None:
        """读回产物字节并更新访问时间，未命中时返回 ``None``。"""
        try:
            entry = self.get(key)
            if entry is None:
                return None
            return pathlib.Path(entry["path"]).read_bytes()
        except FileNotFoundError:
            return None

    def get_json(self, key: str, *, default: Any = None) -> Any:
        """读回 UTF-8 JSON，未命中时返回 ``default``，格式错误抛 ``InputInvalidError``。"""
        payload = self.get_bytes(key)
        if payload is None:
            return default
        try:
            return json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InputInvalidError(f"invalid JSON for cache key {key!r}: {exc}") from exc

    def _put_artifact(
        self,
        key: str,
        artifact_name: str,
        write_artifact: Callable[[pathlib.Path], object],
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        edir = self._entry_dir(key)
        edir.mkdir(parents=True, exist_ok=True)
        dst = edir / artifact_name

        fd, tmp_name = tempfile.mkstemp(prefix=f".{artifact_name}.", suffix=".tmp", dir=str(edir))
        os.close(fd)
        try:
            write_artifact(pathlib.Path(tmp_name))
            os.replace(tmp_name, dst)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        now = time.time()
        size_bytes = int(dst.stat().st_size)
        meta_doc = {
            "key": key,
            "artifact_name": artifact_name,
            "size_bytes": size_bytes,
            "created_ts": now,
            "last_access_ts": now,
            "metadata": dict(metadata or {}),
        }
        write_json(edir / "meta.json", meta_doc)
        if self.max_total_bytes is not None:
            self.evict_to_limit(self.max_total_bytes, protect_keys={key})
        return {
            "key": key,
            "path": str(dst),
            "size_bytes": size_bytes,
            "metadata": dict(metadata or {}),
            "created_ts": now,
        }

    def evict_to_limit(
        self,
        max_bytes: int,
        *,
        protect_keys: set[str] | None = None,
    ) -> list[str]:
        """按最近最少访问顺序淘汰缓存条目，直到总字节数 ``<= max_bytes``。"""
        if max_bytes < 0:
            raise InputInvalidError("max_bytes must be >= 0")
        if not self.root.is_dir():
            return []
        protected = set(protect_keys or ())
        entries: list[tuple[float, str, pathlib.Path, int]] = []
        total = 0
        for child in self.root.iterdir():
            if not child.is_dir():
                continue
            meta_path = child / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                meta = read_json(meta_path)
            except InputInvalidError:
                continue
            size = int(meta.get("size_bytes") or 0)
            access_ts = float(meta.get("last_access_ts") or meta.get("created_ts") or 0.0)
            total += size
            entries.append((access_ts, child.name, child, size))

        entries.sort(key=lambda item: (item[0], item[1]))
        evicted: list[str] = []
        for _, key_name, child_dir, size in entries:
            if total <= max_bytes:
                break
            if key_name in protected:
                continue
            shutil.rmtree(child_dir, ignore_errors=True)
            total -= size
            evicted.append(key_name)
        return evicted

    def stats(self) -> dict[str, int]:
        """返回当前缓存目录的条目数与总字节数。"""
        if not self.root.is_dir():
            return {"entry_count": 0, "total_bytes": 0}
        count = 0
        total = 0
        for child in self.root.iterdir():
            meta_path = child / "meta.json"
            if child.is_dir() and meta_path.is_file():
                try:
                    meta = read_json(meta_path)
                except InputInvalidError:
                    continue
                count += 1
                total += int(meta.get("size_bytes") or 0)
        return {"entry_count": count, "total_bytes": total}
