"""课程大纲知识库：从 data/<地区>/*.yaml 读入，按学科、年级、单元组织知识点。

知识点编号由“学科 + 年级 + 单元名 + 知识点名”计算得出，调整顺序不会改变编号；
改名会产生新编号（旧的掌握记录不再显示），改名前请先评估。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DATA_DIR = Path(__file__).resolve().parent / "data"
# 页面上学科的先后；没列出的学科排在最后。
SUBJECT_ORDER = ["math", "chinese", "english", "physics", "chemistry", "biology", "politics", "history", "geography"]

GRADE_NAMES = {
    1: "一年级", 2: "二年级", 3: "三年级", 4: "四年级", 5: "五年级", 6: "六年级",
    7: "七年级", 8: "八年级", 9: "九年级", 10: "高一", 11: "高二", 12: "高三",
}


def stage_of(grade: int) -> str:
    if grade <= 6:
        return "小学"
    if grade <= 9:
        return "初中"
    return "高中"


def grade_name(grade: int) -> str:
    return GRADE_NAMES.get(grade, f"{grade}年级")


@dataclass(frozen=True)
class Point:
    id: str
    name: str
    subject: str
    grade: int
    unit: str
    order: int


@dataclass
class Subject:
    id: str
    name: str
    region: str
    editions: dict[str, str]
    note: str
    units: dict[int, list[tuple[str, list[Point]]]] = field(default_factory=dict)

    @property
    def grades(self) -> list[int]:
        return sorted(self.units)


def point_id(subject: str, grade: int, unit: str, name: str) -> str:
    digest = hashlib.sha1(f"{unit}/{name}".encode("utf-8")).hexdigest()[:6]
    return f"{subject}-{grade:02d}-{digest}"


class Curriculum:
    def __init__(self, region: str = "henan", folder: Path | None = None) -> None:
        self.folder = folder or DATA_DIR / region
        self.subjects: dict[str, Subject] = {}
        self.points: dict[str, Point] = {}
        for path in sorted(self.folder.glob("*.yaml")):
            self._load(path)
        rank = {name: index for index, name in enumerate(SUBJECT_ORDER)}
        self.subjects = dict(sorted(self.subjects.items(), key=lambda item: rank.get(item[0], len(rank))))

    def _load(self, path: Path) -> None:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        subject = Subject(
            id=raw["subject"],
            name=raw["name"],
            region=raw.get("region", ""),
            editions=raw.get("editions", {}),
            note=raw.get("note", ""),
        )
        order = 0
        for grade, units in sorted(raw["grades"].items()):
            grade = int(grade)
            built: list[tuple[str, list[Point]]] = []
            for unit in units:
                points = []
                for name in unit["points"]:
                    order += 1
                    point = Point(
                        id=point_id(subject.id, grade, unit["unit"], str(name)),
                        name=str(name),
                        subject=subject.id,
                        grade=grade,
                        unit=unit["unit"],
                        order=order,
                    )
                    if point.id in self.points:
                        raise ValueError(f"{path.name} 里有重复的知识点：{grade} {unit['unit']} {name}")
                    self.points[point.id] = point
                    points.append(point)
                built.append((unit["unit"], points))
            subject.units[grade] = built
        self.subjects[subject.id] = subject

    def point(self, kp_id: str) -> Point | None:
        return self.points.get(kp_id)

    def units(self, subject: str, grade: int) -> list[tuple[str, list[Point]]]:
        found = self.subjects.get(subject)
        return found.units.get(grade, []) if found else []

    def points_of(self, subject: str, grade: int) -> list[Point]:
        return [point for _, points in self.units(subject, grade) for point in points]

    def points_upto(self, subject: str, grade: int) -> list[Point]:
        """本年级及以前年级的知识点（孩子带来的题常考到以前学的内容），本年级在前。"""
        found = self.subjects.get(subject)
        if not found:
            return []
        ordered = sorted((g for g in found.grades if g <= grade), reverse=True)
        return [point for g in ordered for point in self.points_of(subject, g)]

    def subjects_for(self, grade: int) -> list[Subject]:
        return [subject for subject in self.subjects.values() if grade in subject.units]

    def summary(self) -> list[dict]:
        return [
            {
                "id": subject.id,
                "name": subject.name,
                "region": subject.region,
                "editions": subject.editions,
                "note": subject.note,
                "grades": subject.grades,
                "count": sum(len(p) for units in subject.units.values() for _, p in units),
            }
            for subject in self.subjects.values()
        ]
