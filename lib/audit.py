"""
审计日志模块
记录 MCP Gateway 所有工具调用
"""

import sqlite3
import json
from datetime import datetime
from pathlib import Path

AUDIT_DB_PATH = Path(__file__).parent.parent / "audit.db"


def init_audit_db():
    """初始化审计数据库"""
    conn = sqlite3.connect(AUDIT_DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            user_id TEXT,
            tool_name TEXT NOT NULL,
            params TEXT,
            result TEXT,
            error TEXT,
            response_time_ms INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(timestamp)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_logs(user_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_tool ON audit_logs(tool_name)")
    conn.commit()
    conn.close()


def log_audit(
    tool_name: str,
    user_id: str = None,
    params: dict = None,
    result: str = None,
    error: str = None,
    response_time_ms: int = None
):
    """记录审计日志"""
    try:
        conn = sqlite3.connect(AUDIT_DB_PATH)
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO audit_logs (timestamp, user_id, tool_name, params, result, error, response_time_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            user_id,
            tool_name,
            json.dumps(params, ensure_ascii=False) if params else None,
            result,
            error,
            response_time_ms
        ))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"审计日志记录失败: {e}")


def query_audit_logs(
    user_id: str = None,
    tool_name: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 100
) -> list:
    """查询审计日志"""
    conn = sqlite3.connect(AUDIT_DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    conditions = []
    params_list = []

    if user_id:
        conditions.append("user_id = ?")
        params_list.append(user_id)
    if tool_name:
        conditions.append("tool_name = ?")
        params_list.append(tool_name)
    if start_date:
        conditions.append("timestamp >= ?")
        params_list.append(start_date)
    if end_date:
        conditions.append("timestamp <= ?")
        params_list.append(end_date)

    where_clause = " AND ".join(conditions) if conditions else "1=1"
    query = f"SELECT * FROM audit_logs WHERE {where_clause} ORDER BY timestamp DESC LIMIT ?"
    params_list.append(limit)

    cursor.execute(query, params_list)
    rows = cursor.fetchall()
    conn.close()

    return [dict(row) for row in rows]


def get_audit_stats(days: int = 7) -> dict:
    """获取审计统计"""
    conn = sqlite3.connect(AUDIT_DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        SELECT COUNT(*) as total,
               COUNT(DISTINCT user_id) as unique_users,
               COUNT(DISTINCT tool_name) as unique_tools
        FROM audit_logs
        WHERE timestamp >= datetime('now', ?)
    """, (f"-{days} days",))

    row = cursor.fetchone()
    stats = {
        "period_days": days,
        "total_calls": row[0] or 0,
        "unique_users": row[1] or 0,
        "unique_tools": row[2] or 0
    }

    cursor.execute("""
        SELECT tool_name, COUNT(*) as count
        FROM audit_logs
        WHERE timestamp >= datetime('now', ?)
        GROUP BY tool_name
        ORDER BY count DESC
        LIMIT 10
    """, (f"-{days} days",))

    stats["top_tools"] = [{"tool": r[0], "count": r[1]} for r in cursor.fetchall()]

    conn.close()
    return stats


# 初始化数据库
init_audit_db()