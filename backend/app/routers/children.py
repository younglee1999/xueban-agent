"""孩子档案、课程大纲、知识地图、今日建议、学习报告。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.kb import GRADE_NAMES, grade_name, stage_of
from app.deps import current_user, get_db, lock_profile, manager_user, own_child
from app.db.models import AskThread, Child, ChildLogin, LoginSession, User
from app.harness import asking
from app.harness import reports as report
from app.routers.account import NewCredentials
from app.security import hash_password

router = APIRouter(prefix="/api", tags=["children"])

MAX_CHILDREN = 5


class ChildIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    grade: int = Field(ge=1, le=12)


def child_view(child: Child) -> dict:
    return {
        "id": child.id,
        "name": child.name,
        "grade": child.grade,
        "grade_name": grade_name(child.grade),
        "stage": stage_of(child.grade),
        "has_login": child.login is not None,
    }


@router.get("/curriculum")
def curriculum(request: Request, user: User = Depends(current_user)):
    return {
        "region": "",
        "grades": [{"grade": g, "name": n, "stage": stage_of(g)} for g, n in GRADE_NAMES.items()],
        "subjects": request.app.state.curriculum.summary(),
    }


@router.get("/children")
def list_children(db: Session = Depends(get_db), user: User = Depends(current_user)):
    if user.role == "child":
        return [child_view(user.profile)]
    rows = db.scalars(select(Child).where(Child.user_id == user.id).order_by(Child.id))
    return [child_view(child) for child in rows]


@router.post("/children")
def add_child(body: ChildIn, db: Session = Depends(get_db), user: User = Depends(manager_user)):
    if user.role == "parent":
        count = db.scalar(select(func.count()).where(Child.user_id == user.id)) or 0
        if count >= MAX_CHILDREN:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"一个账号最多添加 {MAX_CHILDREN} 个孩子")
    child = Child(user_id=user.id, name=body.name.strip(), grade=body.grade)
    db.add(child)
    db.commit()
    return child_view(child)


@router.post("/children/{child_id}/login")
def create_child_login(
    child_id: int, body: NewCredentials, db: Session = Depends(get_db), user: User = Depends(manager_user)
):
    child = own_child(db, child_id, user)
    if child.login is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "这个档案已开通登录")
    login = User(account=body.account, password_hash=hash_password(body.password), role="child")
    db.add(login)
    try:
        db.flush()
        lock_profile(db, child, user)
        db.add(ChildLogin(child_id=child_id, user_id=login.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "账号已占用或档案已开通登录") from None
    db.expire(child, ["login"])
    return child_view(child)


@router.put("/children/{child_id}")
def edit_child(child_id: int, body: ChildIn, db: Session = Depends(get_db), user: User = Depends(manager_user)):
    child = own_child(db, child_id, user)
    lock_profile(db, child, user)
    child.name, child.grade = body.name.strip(), body.grade
    db.commit()
    return child_view(child)


@router.delete("/children/{child_id}")
def delete_child(
    child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(manager_user)
):
    child = own_child(db, child_id, user)
    lock_profile(db, child, user)
    db.refresh(child, ["login"])
    # 学习记录随档案级联删除；作业照片在磁盘上，要单独删掉，不留下未成年人的照片。
    images = list(db.scalars(select(AskThread.image_path).where(AskThread.child_id == child.id)))
    if child.login is not None:
        # 保留账号与用量记录，注销凭据和会话。档案删除时数据库同步解除绑定。
        uid = child.login.user_id
        db.execute(delete(LoginSession).where(LoginSession.user_id == uid))
        db.execute(update(User).where(User.id == uid, User.role == "child").values(password_hash=""))
    db.delete(child)
    db.commit()
    asking.remove_images(images, request.app.state.settings.upload_dir)
    return {"ok": True}


@router.get("/children/{child_id}/map")
def knowledge_map(
    child_id: int,
    request: Request,
    subject: str = Query(max_length=20),
    grade: int = Query(ge=1, le=12),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    child = own_child(db, child_id, user)
    curriculum = request.app.state.curriculum
    if subject not in curriculum.subjects:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "没有这个学科")
    return {"units": report.map_view(db, curriculum, child, subject, grade)}


@router.get("/children/{child_id}/today")
def today(child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    child = own_child(db, child_id, user)
    data = report.today(db, request.app.state.curriculum, child)
    if user.role == "child":
        data.pop("pending_cards", None)
    return data


@router.get("/children/{child_id}/report")
def child_report(
    child_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    child = own_child(db, child_id, user)
    data = report.summary(db, request.app.state.curriculum, child)
    if user.role == "child":
        data.pop("parent_cards", None)
    return data
