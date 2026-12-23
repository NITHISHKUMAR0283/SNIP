import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from src.db import Base, Click, Link, LinkActivity, LinkShare
from src.jobs.link_cleanup import purge_expired_link_event


class LinkExpiryTests(unittest.TestCase):
    def test_expired_delete_event_purges_only_the_matching_trash_state(self) -> None:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(
            engine,
            tables=[
                Link.__table__,
                LinkShare.__table__,
                LinkActivity.__table__,
                Click.__table__,
            ],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        deleted_at = now - timedelta(seconds=5)
        with test_session() as db:
            db.add_all(
                [
                    Link(
                        link_id=1,
                        workspace_id=2,
                        created_by_user_id=3,
                        title="Expired",
                        destination_url="https://expired.test",
                        alias="expired",
                        deleted_at=deleted_at,
                    ),
                    Link(
                        link_id=2,
                        workspace_id=2,
                        created_by_user_id=3,
                        title="Restored",
                        destination_url="https://restored.test",
                        alias="restored",
                        deleted_at=None,
                    ),
                ]
            )
            db.commit()
            with patch(
                "src.jobs.link_cleanup.LINK_RETENTION_PERIOD",
                timedelta(seconds=2),
            ):
                removed = purge_expired_link_event(db, 1, deleted_at, now=now)
                stale_message_removed = purge_expired_link_event(
                    db,
                    2,
                    deleted_at,
                    now=now,
                )
            restored_link = db.scalar(select(Link).where(Link.link_id == 2))
            expired_link = db.get(Link, 1)

        engine.dispose()
        self.assertEqual(removed, 1)
        self.assertEqual(stale_message_removed, 0)
        self.assertIsNotNone(restored_link)
        self.assertIsNone(expired_link)
