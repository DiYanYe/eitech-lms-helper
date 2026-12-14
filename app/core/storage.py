# -*- coding: utf-8 -*-
"""下载索引与资料快照。保留 v1 下载表供只读迁移，不把会话凭据写入快照。"""
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from app import config
from app.utils import path_key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    course_id     TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    local_path    TEXT NOT NULL,
    bytes_total   INTEGER,
    status        TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (course_id, relative_path)
);
CREATE TABLE IF NOT EXISTS file_index (
    path_key TEXT PRIMARY KEY, account TEXT NOT NULL, course_key TEXT NOT NULL,
    data_id TEXT NOT NULL, object_id TEXT NOT NULL, relative_path TEXT NOT NULL,
    local_path TEXT NOT NULL, bytes_total INTEGER NOT NULL, local_ns INTEGER NOT NULL,
    remote_mtime INTEGER, time_text TEXT NOT NULL, size_text TEXT NOT NULL,
    sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_object ON file_index(account, object_id);
CREATE INDEX IF NOT EXISTS idx_course ON file_index(account, course_key, data_id);
CREATE TABLE IF NOT EXISTS listings (
    account TEXT NOT NULL, course_key TEXT NOT NULL, folder TEXT NOT NULL,
    fetched REAL NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (account, course_key, folder)
);
"""

# 轻量迁移：老库缺列时补齐（不重建表、不清数据）
# remote_mtime = 平台文件上传时间（Unix 秒），下载/更新时写入基线，供时间戳校验比对
_MIGRATIONS = {
    "remote_mtime": "ALTER TABLE downloads ADD COLUMN remote_mtime INTEGER",
}


class Storage:
    def __init__(self, db_path: Path = None):
        path = db_path or config.DB_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row   # 记录按列名访问（get_record 的消费方依赖）

        try:
            self.init_schema()
        except Exception:
            self.close()
            raise

    def init_schema(self):
        if self.conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
            return
        # 新库或升级路径可能同时被目录线程和下载线程打开。
        with self.conn:
            self.conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
            cols = {row[1] for row in self.conn.execute("PRAGMA table_info(downloads)")}
            for col, sql in _MIGRATIONS.items():
                if col not in cols:
                    self.conn.execute(sql)
            self.conn.execute("PRAGMA user_version=2")

    def cached_layer(self, account, key, folder):
        row = self.conn.execute(
            "SELECT fetched,payload FROM listings WHERE account=? AND course_key=? AND folder=?",
            (account, key, folder)).fetchone()
        if row:
            return row["fetched"], json.loads(row["payload"])
        return None

    def cache_layer(self, account, key, folder, rows):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO listings VALUES(?,?,?,?,?)",
                (account, key, folder, time.time(), json.dumps(rows, ensure_ascii=False)))

    def lookup(self, account, key, paths, objects, relative_paths=None):
        """按课程、对象和目标路径批量查。跨账号只检查目标被占用，不提供复用源。"""
        sql = "SELECT * FROM downloads WHERE course_id=? AND status='done'"
        params = [key.split("|")[0]]
        # 小批量用旧表联合主键定点读取，避免下载单个文件时加载整门课的历史。
        if relative_paths is not None and len(relative_paths) <= 500:
            if not relative_paths:
                return {}, {}
            sql += f" AND relative_path IN ({','.join('?' * len(relative_paths))})"
            params.extend(relative_paths)
        old = self.conn.execute(sql, params)
        legacy = {r["relative_path"]: dict(r) for r in old}
        # 历史别名也要查询新索引，否则平台更换 objectId 后会回退到已经过期的旧记录。
        paths = set(paths)
        paths.update(path_key(r["local_path"]) for r in legacy.values())
        records = {}
        for field, values in (("path_key", paths), ("object_id", objects)):
            values = list(set(values) - {""})
            for i in range(0, len(values), 500):
                batch = values[i:i + 500]
                sql = f"SELECT * FROM file_index WHERE {field} IN ({','.join('?' * len(batch))})"
                if field == "object_id":
                    sql += " AND account=?"
                    batch.append(account)
                for r in self.conn.execute(sql, batch):
                    records[r["path_key"]] = dict(r)
        return records, legacy

    def save_records(self, records):
        with self.conn:
            self.conn.executemany("""
                INSERT OR REPLACE INTO file_index
                (path_key,account,course_key,data_id,object_id,relative_path,local_path,
                 bytes_total,local_ns,remote_mtime,time_text,size_text,sha256)
                VALUES (:path_key,:account,:course_key,:data_id,:object_id,:relative_path,
                        :local_path,:bytes_total,:local_ns,:remote_mtime,:time_text,:size_text,:sha256)
            """, records)

    def get_record(self, course_id: str, relative_path: str):
        """取下载记录（local_path/bytes_total/remote_mtime）；无记录返回 None。"""
        return self.conn.execute(
            "SELECT local_path, bytes_total, remote_mtime FROM downloads "
            "WHERE course_id=? AND relative_path=? AND status='done'",
            (course_id, relative_path),
        ).fetchone()

    def mark_done(self, course_id: str, relative_path: str, local_path, bytes_total: int,
                  remote_mtime: int = None):
        """记录一次成功下载/更新；remote_mtime 为平台文件上传时间（Unix 秒，未知传 None）。"""
        self.conn.execute(
            "INSERT OR REPLACE INTO downloads "
            "(course_id, relative_path, local_path, bytes_total, status, updated_at, remote_mtime) "
            "VALUES (?,?,?,?,?,?,?)",
            (course_id, relative_path, str(local_path), bytes_total, "done",
             datetime.now().isoformat(timespec="seconds"), remote_mtime),
        )
        self.conn.commit()

    def update_baseline(self, course_id: str, relative_path: str, remote_mtime: int):
        """仅回填平台时间基线（不改动文件与其余记录字段）；记录不存在时不动作。"""
        self.conn.execute(
            "UPDATE downloads SET remote_mtime=? WHERE course_id=? AND relative_path=?",
            (remote_mtime, course_id, relative_path),
        )
        self.conn.commit()

    def clear_course(self, course_id: str):
        """清空某课程下载记录（重测用，不删文件）。"""
        self.conn.execute("DELETE FROM downloads WHERE course_id=?", (course_id,))
        self.conn.commit()

    def close(self):
        self.conn.close()
