"""问老师：孩子拍照或打字带来一道题。

流程：录入员读题 → 孩子确认题目文字 → 标注员挂知识点 → 两位解题员独立求解并比对
（不一致时由裁决员第三次独立求解）→ 教练启发式辅导。
每一步模型调用都经过 harness.invoke：输出先过 guards 把关，失败时有兜底，孩子不会看到报错。
"""

from __future__ import annotations

import asyncio
import base64
import io
import uuid
from functools import partial
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import roles
from app.agents.schemas import Solution
from app.db.models import AskMessage, AskThread, Child
from app.harness import guards, mistakes, student_model
from app.harness.errors import ServiceError
from app.harness.invoke import Harness
from app.harness.practice import answers_match
from app.harness.text import same_by_rules
from app.kb import Curriculum, grade_name

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_SIDE = 1600
MAX_CANDIDATES = 400
CHECK_WORDS = {
    "verified": "两次独立求解结果一致，答案已核验",
    "arbitrated": "两次求解结果不一致，已由第三次独立求解裁决，建议家长再核对一次",
    "unverified": "只有一次求解成功，答案未经交叉核验，仅供参考",
    "unsolved": "没能求出可靠的参考答案，老师会陪你一起分析",
}
ROLE_WORDS = {"child": "学生", "tutor": "老师", "system": "系统"}


def save_image(data: bytes, folder: Path) -> str:
    if not data:
        raise ServiceError("没有收到图片")
    if len(data) > MAX_IMAGE_BYTES:
        raise ServiceError("图片太大了，请换一张不超过 10MB 的")
    try:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
    except Exception as error:  # noqa: BLE001 - Pillow 抛出的异常类型很多
        raise ServiceError("这个文件不是图片，或者已经损坏") from error
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.jpg"
    image.save(path, format="JPEG", quality=85)
    return str(path)


def remove_images(paths: list[str], upload_root: Path) -> None:
    """删除作业照片文件；只删上传目录里的文件，删不掉也不影响主流程。"""
    root = upload_root.resolve()
    for raw in paths:
        if not raw:
            continue
        path = Path(raw).resolve()
        if path.is_file() and path.is_relative_to(root):
            try:
                path.unlink()
            except OSError:
                pass


def image_data_url(path: str) -> str:
    encoded = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _say(db: Session, thread: AskThread, role: str, content: str) -> None:
    db.add(AskMessage(thread_id=thread.id, role=role, content=content))


async def create_thread(
    db: Session,
    h: Harness,
    child: Child,
    *,
    subject: str,
    text: str,
    image: bytes | None,
    upload_dir: Path,
) -> tuple[AskThread, str]:
    """建一条提问。返回（提问, 给孩子的提示）。题目文字要孩子确认后才求解。"""
    text = text.strip()
    if not text and not image:
        raise ServiceError("请拍一张题目照片，或者把题目打出来")
    thread = AskThread(child_id=child.id, subject=subject, stem=text, status="confirm")
    note = "请确认题目文字是否正确，有错就直接修改。"
    saved = ""
    try:
        if image:
            if not text and h.vision:
                await h.reserve()
            saved = save_image(image, upload_dir / str(child.user_id))
            thread.image_path = saved
            if not text and h.vision:
                read = await h.call(
                    roles.READER,
                    "识别这张图片里的题目。",
                    images=[image_data_url(saved)],
                    guard=guards.check_reading,
                    fallback=guards.reading_fallback,
                )
                thread.stem = read.stem
                if read.unclear or read.note:
                    note = f"{read.note or '有些地方没看清'}。请对照照片核对题目文字。"
            elif not text:
                note = "当前模型不能识别图片，请对照照片把题目文字输入进来。"
        db.add(thread)
        h.commit(db, billable=bool(thread.stem.strip()))
    except (Exception, asyncio.CancelledError):
        if saved:
            remove_images([saved], upload_dir)
        raise
    return thread, note


async def _solve(
    h: Harness, spec: roles.RoleSpec, stem: str, image_path: str, grade: int, ref: str
) -> Solution:
    images = [image_data_url(image_path)] if image_path and h.vision else None
    return await h.call(
        spec,
        f"年级：{grade_name(grade)}\n题目：{stem}",
        images=images,
        context={"stem": stem},
        guard=guards.check_solution,
        fallback=guards.solving_fallback,
        ref=ref,
    )


async def _tag(h: Harness, curriculum: Curriculum, thread: AskThread, grade: int) -> list[str]:
    candidates = curriculum.points_upto(thread.subject, grade)[:MAX_CANDIDATES]
    if not candidates:
        return []
    listing = "\n".join(f"{p.id}：{grade_name(p.grade)} {p.unit} / {p.name}" for p in candidates)
    tag = await h.call(
        roles.TAGGER,
        f"题目：{thread.stem}\n\n候选知识点：\n{listing}",
        context={"candidates": [p.id for p in candidates]},
        guard=partial(guards.check_tagging, candidates={p.id for p in candidates}),
        fallback=guards.tagging_fallback,
        ref=f"ask:{thread.id}",
    )
    return tag.kp_ids


async def confirm_and_solve(
    db: Session, h: Harness, curriculum: Curriculum, child: Child, thread: AskThread, stem: str
) -> AskThread:
    stem = stem.strip()
    if not stem:
        raise ServiceError("题目文字不能为空")
    if thread.status != "confirm":
        raise ServiceError("这道题已经确认过了")
    await h.reserve()
    thread.stem = stem
    ref = f"ask:{thread.id}"
    first, second = await asyncio.gather(
        _solve(h, roles.SOLVER, stem, thread.image_path, child.grade, ref),
        _solve(h, roles.SOLVER_ALT, stem, thread.image_path, child.grade, ref),
    )
    thread.kp_ids = await _tag(h, curriculum, thread, child.grade)
    good = [result for result in (first, second) if result.ok]
    chosen: Solution | None = None
    if len(good) == 2:
        same, reason = await answers_match(h, stem, first.answer, second.answer, ref=ref, tolerant=True)
        if same:
            chosen, thread.check_state = first, "verified"
        else:
            judge = await _solve(
                h,
                roles.ARBITER,
                f"{stem}\n\n老师A的答案：{first.answer}\n老师B的答案：{second.answer}",
                thread.image_path,
                child.grade,
                ref,
            )
            if judge.ok:
                chosen, thread.check_state = judge, "arbitrated"
                thread.check_note = f"老师A：{first.answer}；老师B：{second.answer}；裁决：{judge.answer}（{reason}）"
            else:
                chosen, thread.check_state = first, "unverified"
                thread.check_note = f"两次求解不一致（A：{first.answer}；B：{second.answer}），裁决失败"
    elif len(good) == 1:
        chosen, thread.check_state = good[0], "unverified"
    else:
        thread.check_state = "unsolved"
        thread.check_note = first.issue or second.issue
    if chosen is not None:
        thread.answer = chosen.answer
        thread.steps = chosen.steps
        thread.key_idea = chosen.key_idea
    thread.status = "ready"
    _say(db, thread, "system", CHECK_WORDS[thread.check_state])
    _say(db, thread, "tutor", "题目确认好了。你先自己试试：读完题，你觉得它在问什么？第一步打算怎么做？")
    h.commit(db, billable=False)
    return thread


def history(db: Session, thread: AskThread) -> list[AskMessage]:
    return list(
        db.scalars(select(AskMessage).where(AskMessage.thread_id == thread.id).order_by(AskMessage.id))
    )


async def chat(
    db: Session, h: Harness, child: Child, thread: AskThread, message: str, *, reveal: bool = False
) -> str:
    if thread.status != "ready":
        raise ServiceError("请先确认题目文字")
    message = message.strip()
    if not message and not reveal:
        raise ServiceError("说点什么吧")
    # 先读历史、在内存里拼上这一轮，等模型回话后再一起写库：等模型的几十秒里不占着数据库写锁。
    said = [(m.role, m.content) for m in history(db, thread)]
    new: list[tuple[str, str]] = []
    if message:
        new.append(("child", message))
    if reveal:
        new.append(("child", "（请求查看解答）"))
    lines = [f"{ROLE_WORDS.get(role, '系统')}：{content}" for role, content in (said + new)[-12:]]
    reference = (
        f"最终答案：{thread.answer}\n步骤：{'；'.join(thread.steps)}\n思路：{thread.key_idea}"
        if thread.answer
        else "（没有可靠的参考答案，请和学生一起分析，不要给出不确定的结论）"
    )
    request = (
        f"年级：{grade_name(child.grade)}\n题目：{thread.stem}\n"
        f"参考解答（只给你看）：\n{reference}\n答案核验情况：{CHECK_WORDS.get(thread.check_state, '')}\n\n"
        f"对话记录：\n" + "\n".join(lines)
    )
    if reveal:
        request += "\n\n学生已请求查看解答：请按步骤完整讲解，并说明每一步的理由。"
    turn = await h.call(
        roles.TUTOR,
        request,
        context={"reveal": reveal, "answer": thread.answer},
        guard=partial(guards.check_tutor, answer=thread.answer, stem=thread.stem, reveal=reveal),
        fallback=partial(guards.tutor_fallback, reveal=reveal, answer=thread.answer, steps=thread.steps),
        ref=f"ask:{thread.id}",
    )
    for role, content in new:
        _say(db, thread, role, content)
    _say(db, thread, "tutor", turn.reply)
    if reveal:
        thread.revealed = True
        if not thread.solved:
            _remember(db, child, thread, "没做出来，看了解答")
    h.commit(db)
    return turn.reply


async def submit_answer(db: Session, h: Harness, child: Child, thread: AskThread, answer: str) -> dict:
    answer = answer.strip()
    if thread.status != "ready":
        raise ServiceError("请先确认题目文字")
    if not answer:
        raise ServiceError("先写下你的答案")
    if not thread.answer:
        raise ServiceError("这道题没有可靠的参考答案，没法自动判断，请和老师继续讨论")
    if same_by_rules(thread.answer, answer):
        right = True
    else:
        right, _ = await answers_match(h, thread.stem, thread.answer, answer, ref=f"ask:{thread.id}")
    _say(db, thread, "child", f"我的答案：{answer}")
    if right:
        verdict = "correct"
        text = "答对了！" if not thread.revealed else "答对了，不过这次是看过解答的，过几天再试一道类似的。"
        if not thread.revealed:
            thread.solved = True
    else:
        verdict = "wrong"
        text = "和参考答案不一样。说说你是怎么算的？我们一起找找问题。"
        _remember(db, child, thread, "自己作答没做对")
    for kp_id in thread.kp_ids:
        student_model.record(
            db,
            child_id=child.id,
            kp_id=kp_id,
            subject=thread.subject,
            score=1.0 if right and not thread.revealed else 0.0,
            weight=0.8,
        )
    _say(db, thread, "tutor", text)
    h.commit(db, billable=False)
    return {"verdict": verdict, "message": text}


def _remember(db: Session, child: Child, thread: AskThread, note: str) -> None:
    mistakes.add_mistake(
        db,
        child_id=child.id,
        subject=thread.subject,
        kp_ids=thread.kp_ids,
        source="ask",
        source_id=thread.id,
        stem=thread.stem,
        answer=thread.answer,
        steps=thread.steps,
        note=note,
    )
