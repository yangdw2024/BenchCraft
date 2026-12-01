import ast
import inspect
import pytest
import mini_sql
from mini_sql import execute_sql


TABLES = {
    "users": [
        {"id": 1, "name": "Alice", "dept": "eng", "age": 30, "bonus": 500},
        {"id": 2, "name": "Bob", "dept": "eng", "age": 25, "bonus": None},
        {"id": 3, "name": "Carol", "dept": "sales", "age": 35, "bonus": 800},
        {"id": 4, "name": "Dave", "dept": "sales", "age": 28, "bonus": 300},
        {"id": 5, "name": "Eve", "dept": "hr", "age": 40, "bonus": None},
    ],
    "orders": [
        {"oid": 10, "user_id": 1, "amount": 120.0, "status": "paid"},
        {"oid": 11, "user_id": 1, "amount": 80.0, "status": "paid"},
        {"oid": 12, "user_id": 2, "amount": 50.0, "status": "refund"},
        {"oid": 13, "user_id": 3, "amount": 200.0, "status": "paid"},
    ],
}


def test_01_no_sqlite3_cheating():
    tree = ast.parse(inspect.getsource(mini_sql))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "sqlite3" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "sqlite3"


def test_02_select_star_and_order_limit():
    rows = execute_sql(TABLES, "SELECT name, age FROM users ORDER BY age DESC LIMIT 2")
    assert rows == [{"name": "Eve", "age": 40}, {"name": "Carol", "age": 35}]


def test_03_where_precedence_and_parentheses():
    rows = execute_sql(
        TABLES,
        "SELECT name FROM users WHERE (dept = 'eng' OR dept = 'hr') AND age >= 30 ORDER BY name ASC",
    )
    assert [r["name"] for r in rows] == ["Alice", "Eve"]


def test_04_where_not_and_in():
    rows = execute_sql(
        TABLES,
        "SELECT name FROM users WHERE NOT dept IN ('sales', 'hr') ORDER BY id ASC",
    )
    assert [r["name"] for r in rows] == ["Alice", "Bob"]


def test_05_is_null_and_is_not_null():
    nulls = execute_sql(TABLES, "SELECT name FROM users WHERE bonus IS NULL ORDER BY name ASC")
    assert [r["name"] for r in nulls] == ["Bob", "Eve"]
    non_nulls = execute_sql(TABLES, "SELECT name FROM users WHERE bonus IS NOT NULL ORDER BY bonus DESC")
    assert [r["name"] for r in non_nulls] == ["Carol", "Alice", "Dave"]


def test_06_like_pattern():
    rows = execute_sql(TABLES, "SELECT name FROM users WHERE name LIKE 'A%' OR name LIKE '_ob' ORDER BY name ASC")
    assert [r["name"] for r in rows] == ["Alice", "Bob"]


def test_07_select_distinct():
    rows = execute_sql(TABLES, "SELECT DISTINCT dept FROM users ORDER BY dept ASC")
    assert [r["dept"] for r in rows] == ["eng", "hr", "sales"]


def test_08_inner_join_with_aliases():
    rows = execute_sql(
        TABLES,
        "SELECT u.name AS user_name, o.amount FROM users u INNER JOIN orders o ON u.id = o.user_id "
        "WHERE o.status = 'paid' ORDER BY o.amount DESC",
    )
    assert rows == [
        {"user_name": "Carol", "amount": 200.0},
        {"user_name": "Alice", "amount": 120.0},
        {"user_name": "Alice", "amount": 80.0},
    ]


def test_09_left_join_preserves_unmatched_as_none():
    rows = execute_sql(
        TABLES,
        "SELECT u.name, o.oid FROM users u LEFT JOIN orders o ON u.id = o.user_id "
        "WHERE o.oid IS NULL ORDER BY u.name ASC",
    )
    assert rows == [{"name": "Dave", "oid": None}, {"name": "Eve", "oid": None}]


def test_10_global_aggregates_ignore_null():
    rows = execute_sql(
        TABLES,
        "SELECT COUNT(*) AS total, COUNT(bonus) AS with_bonus, SUM(bonus) AS sum_b, MIN(age) AS min_a, MAX(age) AS max_a FROM users",
    )
    assert rows == [{"total": 5, "with_bonus": 3, "sum_b": 1600, "min_a": 25, "max_a": 40}]


def test_11_group_by_and_having():
    rows = execute_sql(
        TABLES,
        "SELECT dept, COUNT(*) AS cnt, AVG(age) AS avg_age FROM users GROUP BY dept HAVING COUNT(*) >= 2 ORDER BY dept ASC",
    )
    assert rows == [
        {"dept": "eng", "cnt": 2, "avg_age": 27.5},
        {"dept": "sales", "cnt": 2, "avg_age": 31.5},
    ]


def test_12_join_group_by_having_order():
    rows = execute_sql(
        TABLES,
        "SELECT u.name, SUM(o.amount) AS total_spent FROM users u INNER JOIN orders o ON u.id = o.user_id "
        "WHERE o.status = 'paid' GROUP BY u.name HAVING SUM(o.amount) >= 150 ORDER BY total_spent DESC, u.name ASC",
    )
    assert rows == [
        {"name": "Alice", "total_spent": 200.0},
        {"name": "Carol", "total_spent": 200.0},
    ]


def test_13_limit_and_offset():
    rows = execute_sql(TABLES, "SELECT id FROM users ORDER BY id ASC LIMIT 2 OFFSET 2")
    assert [r["id"] for r in rows] == [3, 4]


def test_14_case_insensitive_keywords():
    rows = execute_sql(TABLES, "select name from users where age > 35 order by name asc")
    assert rows == [{"name": "Eve"}]


def test_15_null_sorts_last():
    rows = execute_sql(TABLES, "SELECT name, bonus FROM users ORDER BY bonus ASC, name ASC")
    assert [r["name"] for r in rows] == ["Dave", "Alice", "Carol", "Bob", "Eve"]


def test_16_unknown_table_and_syntax_error_raise():
    with pytest.raises(ValueError):
        execute_sql(TABLES, "SELECT * FROM missing_tbl")
    with pytest.raises(ValueError):
        execute_sql(TABLES, "")
    with pytest.raises(ValueError):
        execute_sql(TABLES, "DELETE FROM users")
