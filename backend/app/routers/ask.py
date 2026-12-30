"""问老师：拍照或打字带来一道题，答案经双重求解核验后辅导。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.kb import Curriculum
from app.deps import current_user, get_db, harness, own_child, own_record
from app.db.models import AskThread, User
from app.harness import asking

router = APIRouter(prefix="/api", tags=["ask"])


class StemIn(BaseModel):
    stem: str = Field(min_length=1, max_length=4000)


class ChatIn(BaseModel):
    message: str = Field(default="", max_length=2000)
    reveal: bool = False


class AnswerIn(BaseModel):
    answer: str = Field(min_length=1, max_length=2000)


def thread_view(db: Session, curriculum: Curriculum, thread: AskThread, *, full: bool = True) -> dict:
    open_answer = thread.revealed or thread.solved
    view = {
        "id": thread.id,
        "child_id": thread.child_id,
        "subject": thread.subject,
        "stem": thread.stem,
        "status": thread.status,
        "check_state": thread.check_state,
        "check_words": asking.CHECK_WORDS.get(thread.check_state, ""),
        "check_note": thread.check_note if open_answer else "",
        "kp_names": [p.name for p in (curriculum.point(k) for k in thread.kp_ids) if p],
        "has_image": bool(thread.image_path),
        "revealed": thread.revealed,
        "solved": thread.solved,
        "has_answer": bool(thread.answer),
        "answer": thread.answer if open_answer else None,
        "steps": thread.steps if open_answer else None,
        "key_idea": thread.key_idea if open_answer else None,
        "created_at": thread.created_at.isoformat(),
    }
    if full:
        view["messages"] = [
            {"role": m.role, "content": m.content} for m in asking.history(db, thread)
        ]
    return view


@router.post("/children/{child_id}/ask")
async def ask(
    child_id: int,
    request: Request,
    subject: str = Form(max_length=20),
    text: str = Form(default="", max_length=4000),
    image: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    child = own_child(db, child_id, user)
    curriculum = request.app.state.curriculum
    if subject not in curriculum.subjects:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有这个学科")
    # 只多读 1 个字节，够判断“超过上限”即可，不把超大文件整个读进内存。
    data = await image.read(asking.MAX_IMAGE_BYTES + 1) if image is not None and image.filename else None
    thread, note = await asking.create_thread(
        db,
        harness(request, db, user, child),
        child,
        subject=subject,
        text=text,
        image=data,
        upload_dir=request.app.state.settings.upload_dir,
    )
    return {"note": note, "thread": thread_view(db, curriculum, thread)}


@router.get("/children/{child_id}/ask")
def list_threads(child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    child = own_child(db, child_id, user)
    rows = db.scalars(
        select(AskThread).where(AskThread.child_id == child.id).order_by(AskThread.id.desc()).limit(50)
    )
    return [thread_view(db, request.app.state.curriculum, row, full=False) for row in rows]


@router.get("/ask/{thread_id}")
def get_thread(thread_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    thread, _ = own_record(db, AskThread, thread_id, user)
    return thread_view(db, request.app.state.curriculum, thread)


@router.put("/ask/{thread_id}/confirm")
async def confirm(
    thread_id: int, body: StemIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    thread, child = own_record(db, AskThread, thread_id, user)
    curriculum = request.app.state.curriculum
    await asking.confirm_and_solve(db, harness(request, db, user, child), curriculum, child, thread, body.stem)
    return thread_view(db, curriculum, thread)


@router.post("/ask/{thread_id}/chat")
async def chat(
    thread_id: int, body: ChatIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    thread, child = own_record(db, AskThread, thread_id, user)
    await asking.chat(db, harness(request, db, user, child), child, thread, body.message, reveal=body.reveal)
    return thread_view(db, request.app.state.curriculum, thread)


@router.post("/ask/{thread_id}/answer")
async def answer(
    thread_id: int, body: AnswerIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    thread, child = own_record(db, AskThread, thread_id, user)
    result = await asking.submit_answer(db, harness(request, db, user, child), child, thread, body.answer)
    return {"result": result, "thread": thread_view(db, request.app.state.curriculum, thread)}


@router.get("/ask/{thread_id}/image")
def thread_image(thread_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    thread, _ = own_record(db, AskThread, thread_id, user)
    path = Path(thread.image_path) if thread.image_path else None
    upload_root = request.app.state.settings.upload_dir.resolve()
    if path is None or not path.is_file() or not path.resolve().is_relative_to(upload_root):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有图片")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
