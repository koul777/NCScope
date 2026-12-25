"""빈 DB를 두 프로세스가 동시에 열어도 서버가 켜지는지, 시험끼리 자료를 물려주지 않는지 확인한다."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import OperationalError

from app import db, init_db
from app.services import ncs_mcp_client


def _engine(path):
    return create_engine(f"sqlite:///{path.as_posix()}", future=True)


def test_tables_created_by_another_process_in_between_do_not_stop_the_start(tmp_path) -> None:
    mine, other = _engine(tmp_path / "ncscope.db"), _engine(tmp_path / "ncscope.db")
    created: list[str] = []

    @event.listens_for(mine, "before_cursor_execute")
    def other_process_is_faster(_conn, _cursor, statement, *_args) -> None:
        if "CREATE TABLE" in statement and len(created) < 3:
            missing = [table for table in db.Base.metadata.sorted_tables if table.name not in created]
            created.append(missing[0].name)
            db.Base.metadata.create_all(other, tables=[missing[0]])

    with patch.object(init_db, "engine", mine):
        init_db.init_db()

    assert len(created) == 3
    assert set(inspect(mine).get_table_names()) == set(db.Base.metadata.tables)
    mine.dispose()
    other.dispose()


def test_other_database_errors_still_stop_the_start(tmp_path) -> None:
    broken = _engine(tmp_path / "missing-folder" / "ncscope.db")
    with patch.object(init_db, "engine", broken), pytest.raises(OperationalError, match="unable to open"):
        init_db.init_db()


def test_replaced_catalog_is_gone_in_the_next_test() -> None:
    """목록을 바꿔치기한 시험이 먼저 돌면, 그 목록으로 만든 캐시가 남아 가운뎃점을 되살리지 못했다."""
    with patch.object(ncs_mcp_client, "_official_details_by_name_key", lambda: {}):
        ncs_mcp_client._detail_query_names("보일러설치정비")
        ncs_mcp_client._active_official_detail_codes()
    assert "보일러설치·정비" in ncs_mcp_client._detail_query_names("보일러설치정비")
    assert ncs_mcp_client._active_official_detail_codes()


def test_tests_do_not_use_the_database_in_the_working_folder() -> None:
    assert not db.DATABASE_URL.endswith("/./ncscope.db")
