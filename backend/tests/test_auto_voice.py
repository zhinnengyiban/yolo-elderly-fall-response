"""自动语音询问后台任务的筛选、去重和自动提交测试。"""

from __future__ import annotations

import sys
from datetime import timedelta

import pytest

from app.models import FallEvent
from app.schemas import EventCreate
from app.services import auto_voice, voice_confirmation
from app.services.auto_voice import auto_voice_scan_once
from app.services.events import create_event
from app.services.voice_confirmation import VoiceDialogResult
from app.timeutils import utcnow


@pytest.fixture(autouse=True)
def clean_auto_voice_state():
    auto_voice.reset_auto_voice_state()
    yield
    auto_voice.reset_auto_voice_state()


@pytest.mark.skipif(sys.platform != "win32", reason="自动语音流程依赖 Windows System.Speech")
def test_auto_voice_only_prompts_new_pending_events_once(db, seeded, monkeypatch):
    t0 = utcnow()
    elder_id = seeded["elder"].id
    opened_before_start = create_event(
        db, EventCreate(elder_id=elder_id, model_confidence=0.8), now=t0
    )
    since = t0 + timedelta(seconds=5)
    first = create_event(
        db, EventCreate(elder_id=elder_id, model_confidence=0.8), now=since
    )

    monkeypatch.setattr(
        voice_confirmation,
        "run_voice_dialog",
        lambda: VoiceDialogResult(True, "我没事", 0.99),
    )
    assert auto_voice_scan_once(db, since) == [first.id]
    db.expire_all()
    assert db.get(FallEvent, first.id).status == "DOWNGRADED"
    assert db.get(FallEvent, opened_before_start.id).status == "AWAITING_RESPONSE"
    assert auto_voice_scan_once(db, since) == []

    silent = create_event(
        db,
        EventCreate(elder_id=elder_id, model_confidence=0.8),
        now=since + timedelta(seconds=5),
    )
    monkeypatch.setattr(
        voice_confirmation,
        "run_voice_dialog",
        lambda: VoiceDialogResult(False, None, None),
    )
    assert auto_voice_scan_once(db, since) == [silent.id]
    db.expire_all()
    assert db.get(FallEvent, silent.id).status == "AWAITING_RESPONSE"
    assert auto_voice_scan_once(db, since) == []
