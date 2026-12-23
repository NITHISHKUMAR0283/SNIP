import json
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4
from unittest.mock import patch

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from src.db import Base, Click, LinkActivity
from src.jobs.click_worker import process_click_message


class FakeMessage:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.message_id = "click-message"
        self.acked = False
        self.rejected = False
        self.requeue = None

    def process(self, requeue: bool):
        self.requeue = requeue
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.acked = exc_type is None
        return False

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


class ClickWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_replayed_click_event_creates_one_click_and_activity(self) -> None:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(
            engine,
            tables=[Click.__table__, LinkActivity.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def test_worker_session():
            db = test_session()
            try:
                yield db
            finally:
                db.close()

        event_id = str(uuid4())
        body = json.dumps(
            {
                "event_id": event_id,
                "link_id": 1,
                "ip_address": "192.0.2.1",
                "user_agent": "test-client",
                "clicked_at": datetime.now(timezone.utc).isoformat(),
            }
        ).encode("utf-8")
        first = FakeMessage(body)
        replay = FakeMessage(body)

        with patch("src.jobs.click_worker.worker_session", test_worker_session):
            await process_click_message(first)
            for _ in range(5000):
                await process_click_message(replay)

        with test_session() as db:
            click_count = db.scalar(select(func.count()).select_from(Click))
            activity_count = db.scalar(
                select(func.count()).select_from(LinkActivity)
            )
        engine.dispose()

        self.assertEqual(click_count, 1)
        self.assertEqual(activity_count, 1)
        self.assertTrue(first.acked)
        self.assertTrue(replay.acked)

