"""工作室离线管理机构账号及其发码权限。"""

from __future__ import annotations

import argparse
import warnings
from getpass import GetPassWarning, getpass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.db.migrations import upgrade
from app.db.models import User
from app.routers.account import Register
from app.security import hash_password


def _new_institution(account: str, name: str) -> User:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("机构密码：")
            if password != getpass("确认密码："):
                raise SystemExit("两次输入的密码不一致")
        data = Register(account=account, name=name, password=password)
    except (GetPassWarning, EOFError):
        raise SystemExit("请在支持隐藏输入的终端运行") from None
    except ValidationError:
        raise SystemExit("账号需 3–80 个字符，密码需 8–128 个字符，名称最多 40 个字符") from None
    return User(
        account=data.account, display_name=data.name.strip(),
        password_hash=hash_password(data.password), role="institution",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create-institution", help="创建机构账号")
    create.add_argument("account")
    create.add_argument("--name", default="")
    actions.add_parser("grant-issue", help="授予发码权限").add_argument("account")
    actions.add_parser("revoke-issue", help="收回发码权限").add_argument("account")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error("请检查命令参数，密码请在提示后输入")
    new = _new_institution(args.account, args.name) if args.action == "create-institution" else None
    engine = make_engine(Settings.from_env().database_url)
    try:
        upgrade(engine)
        with make_sessionmaker(engine).begin() as db:
            if new is not None:
                db.add(new)
            else:
                user = db.scalar(select(User).where(
                    User.account == args.account.strip().lower(), User.role == "institution"
                ))
                if user is None:
                    raise SystemExit("找不到该机构账号")
                user.can_issue = args.action == "grant-issue"
    except IntegrityError:
        raise SystemExit("账号已占用") from None
    finally:
        engine.dispose()
    print("操作成功")


if __name__ == "__main__":
    main()
