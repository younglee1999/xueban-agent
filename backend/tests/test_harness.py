"""引擎（harness）的测试：把关、兜底、重试、决策日志、难度档、旧库补列。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app.agents import roles
from app.agents.schemas import GradingResult, Hint, QuestionTag, TutorTurn
from app.db import make_engine, make_sessionmaker
from app.db.migrations import upgrade
from app.db.models import DecisionLog
from app.harness import guards
from app.harness.errors import Rejected
from app.harness.invoke import ACCEPTED, FAILED, FALLBACK, REWRITTEN, Harness
from app.llm import LLMError, MockModel
from app.main import create_app
from tests.test_app import add_child, first_point, make_settings, signup

# ---------- 把关（纯函数） ----------


def test_hint_that_leaks_answer_is_replaced():
    final, changes = guards.check_hint(Hint(hint="答案是 42.5，直接写上去"), answer="42.5", stem="求 x", level=2)
    assert "42.5" not in final.hint and changes


def test_short_answers_are_not_treated_as_leaks():
    final, changes = guards.check_hint(Hint(hint="先算出 x 等于几"), answer="3", stem="求 x", level=1)
    assert final.hint == "先算出 x 等于几" and not changes


def test_tutor_cannot_reveal_answer_before_student_asks():
    turn = TutorTurn(reply="最终答案就是 x=12，你写上去吧")
    hidden, changes = guards.check_tutor(turn, answer="x=12", stem="解方程 2x=24", reveal=False)
    assert "x=12" not in hidden.reply and changes
    shown, changes = guards.check_tutor(turn, answer="x=12", stem="解方程 2x=24", reveal=True)
    assert shown.reply == turn.reply and not changes


def test_grading_verdict_is_whitelisted():
    final, changes = guards.check_grading(GradingResult(verdict="almost", feedback="差一点"), answer="12", stem="")
    assert final.verdict == "wrong" and changes


def test_tagging_keeps_only_known_ids():
    final, changes = guards.check_tagging(QuestionTag(kp_ids=["a", "x", "b", "c"]), candidates={"a", "b", "c"})
    assert final.kp_ids == ["a", "b"] and changes


def test_draft_without_answer_is_rejected():
    from app.agents.schemas import DraftQuestion

    with pytest.raises(Rejected):
        guards.check_draft(DraftQuestion(stem="题目", answer=""))


# ---------- 统一入口 ----------


class _Scripted(MockModel):
    """按顺序吐出预先写好的回答；回答是异常就抛出。"""

    def __init__(self, replies: list) -> None:
        super().__init__(seed=0)
        self.replies = list(replies)
        self.calls = 0

    async def chat(self, task, messages, *, json_mode, temperature, context):
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply, ensure_ascii=False)


async def _no_wait(_seconds: float) -> None:
    return None


@pytest.fixture
def sessions(tmp_path):
    engine = make_engine(f"sqlite:///{(tmp_path / 'h.db').as_posix()}")
    upgrade(engine)
    maker = make_sessionmaker(engine)
    from app.db.models import User

    with maker() as db:
        db.add(User(id=1, account="u", password_hash="x"))
        db.commit()
    return maker


def _logs(sessions) -> list[DecisionLog]:
    with sessions() as db:
        return list(db.query(DecisionLog).order_by(DecisionLog.id))


def test_retryable_errors_are_retried(sessions):
    model = _Scripted([LLMError("超时", retryable=True), {"hint": "想想已知条件"}])
    h = Harness(model, sessions, user_id=1, sleep=_no_wait)
    result = asyncio.run(h.call(roles.HINTER, "题目"))
    assert result.hint == "想想已知条件" and model.calls == 2
    assert _logs(sessions)[-1].status == ACCEPTED


def test_non_retryable_error_uses_fallback_and_is_logged(sessions):
    model = _Scripted([LLMError("密钥错误")])
    h = Harness(model, sessions, user_id=1, sleep=_no_wait)
    result = asyncio.run(h.call(roles.HINTER, "题目", fallback=lambda: guards.hint_fallback(1)))
    assert result.hint == guards.hint_text(1) and model.calls == 1
    log = _logs(sessions)[-1]
    assert log.status == FALLBACK and "密钥错误" in log.error


def test_failure_without_fallback_raises_and_is_logged(sessions):
    h = Harness(_Scripted([LLMError("密钥错误")]), sessions, user_id=1, sleep=_no_wait)
    with pytest.raises(LLMError):
        asyncio.run(h.call(roles.HINTER, "题目"))
    assert _logs(sessions)[-1].status == FAILED


def test_guard_rewrite_is_logged_with_original_proposal(sessions):
    h = Harness(_Scripted([{"hint": "答案是 42.5"}]), sessions, user_id=1, sleep=_no_wait)
    from functools import partial

    asyncio.run(h.call(roles.HINTER, "题目", guard=partial(guards.check_hint, answer="42.5", stem="", level=1)))
    log = _logs(sessions)[-1]
    assert log.status == REWRITTEN and "42.5" in log.proposal and "42.5" not in log.final and log.changes


# ---------- 接口层：决策日志与难度档 ----------


class _LeakyTutor(MockModel):
    async def chat(self, task, messages, *, json_mode, temperature, context):
        if task == "tutor" and not context.get("reveal"):
            return json.dumps({"reply": f"答案就是 {context.get('answer')}，写上吧"}, ensure_ascii=False)
        return await super().chat(task, messages, json_mode=json_mode, temperature=temperature, context=context)


def test_parent_sees_rewritten_outputs_only_for_own_child(tmp_path):
    app = create_app(make_settings(tmp_path), model_override=_LeakyTutor(seed=3))
    alice = signup(app, "alice")
    child_id = add_child(alice)
    thread = alice.post(f"/api/children/{child_id}/ask", data={"subject": "math", "text": "计算 120 + 305 = ?"}).json()["thread"]
    alice.put(f"/api/ask/{thread['id']}/confirm", json={"stem": thread["stem"]})
    reply = alice.post(f"/api/ask/{thread['id']}/chat", json={"message": "不会"}).json()["messages"][-1]["content"]
    assert "425" not in reply

    flagged = alice.get(f"/api/children/{child_id}/decisions").json()
    assert any(d["role"] == "教练" and d["status"] == "rewritten" for d in flagged)
    assert all(d["status"] != "accepted" for d in flagged)
    assert len(alice.get(f"/api/children/{child_id}/decisions", params={"scope": "all"}).json()) > len(flagged)

    bob = signup(app, "bob")
    assert bob.get(f"/api/children/{child_id}/decisions").status_code == 404


def _tier(client: TestClient, child_id: int, kp_id: str) -> int:
    units = client.get(f"/api/children/{child_id}/map", params={"subject": "math", "grade": 7}).json()["units"]
    return next(p for u in units for p in u["points"] if p["id"] == kp_id)["tier"]


def test_difficulty_tier_moves_with_results(app):
    from app.llm.mock import _calc

    client = signup(app, "alice")
    child_id = add_child(client)
    kp_id = first_point(client, child_id)
    assert _tier(client, child_id, kp_id) == 2

    exercise = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id}).json()
    assert exercise["difficulty"] == 2
    done = client.post(f"/api/exercises/{exercise['id']}/answer", json={"answer": _calc(exercise["stem"])}).json()
    assert done["result"]["tier_change"] and _tier(client, child_id, kp_id) == 3

    harder = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id}).json()
    assert harder["difficulty"] == 3
    client.post(f"/api/exercises/{harder['id']}/hint", json={"level": 1})
    client.post(f"/api/exercises/{harder['id']}/answer", json={"answer": _calc(harder["stem"])})
    assert _tier(client, child_id, kp_id) == 3  # 靠提示做对：留在本档

    stuck = client.post(f"/api/children/{child_id}/exercises", json={"kp_id": kp_id}).json()
    shown = client.post(f"/api/exercises/{stuck['id']}/reveal").json()
    assert shown["tier_change"] and _tier(client, child_id, kp_id) == 2


@pytest.fixture
def app(tmp_path):
    return create_app(make_settings(tmp_path), model_override=MockModel(seed=7))


# ---------- 旧库补列 ----------


def test_upgrade_adds_missing_columns_to_old_database(tmp_path):
    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    old = create_engine(url)
    with old.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE masteries (id INTEGER PRIMARY KEY, child_id INTEGER, kp_id VARCHAR(40), "
                "subject VARCHAR(20), level FLOAT, attempts INTEGER, correct INTEGER, last_at DATETIME)"
            )
        )
        connection.execute(
            text("INSERT INTO masteries (child_id, kp_id, subject, level, attempts, correct) VALUES (1, 'k', 'math', 0.5, 2, 1)")
        )
    old.dispose()

    engine = make_engine(url)
    added = upgrade(engine)
    assert "masteries.tier" in added and "masteries.tier_reason" in added
    columns = {c["name"] for c in inspect(engine).get_columns("masteries")}
    assert {"tier", "tier_reason"} <= columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT tier FROM masteries")).scalar() == 2
    assert upgrade(engine) == []
