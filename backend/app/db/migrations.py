"""启动时自动升级数据库。

数据表用 create_all 建：新表会自动建出来，但老库里已有的表不会多出新加的列。
这里在启动时对比数据表定义和库里的实际列，缺的列用 ALTER TABLE 补上（带默认值）。
只处理“加列”这一种向后兼容的变化；删列、改类型、改约束请接入 Alembic。
"""

from __future__ import annotations

from sqlalchemy import Column, Engine, inspect, text

from app.db import models  # noqa: F401 - 导入后数据表才会登记到 Base.metadata
from app.db.base import Base


def _default_sql(column: Column) -> str | None:
    default = column.default
    if default is None or not getattr(default, "is_scalar", False):
        return None
    value = default.arg
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def upgrade(engine: Engine) -> list[str]:
    """建好缺的表、补上缺的列，返回补了哪些列（“表.列”）。"""
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    added: list[str] = []
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                default = _default_sql(column)
                if not column.nullable and default is None:
                    raise RuntimeError(f"无法自动给 {table.name} 补上必填列 {column.name}：没有默认值")
                sql = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {column.type.compile(engine.dialect)}"
                if default is not None:
                    sql += f" DEFAULT {default}"
                if not column.nullable:
                    sql += " NOT NULL"
                connection.execute(text(sql))
                added.append(f"{table.name}.{column.name}")
    return added
