"""课程与学习页。stuenc 来自跳转，作业授权另取 workEnc。"""
import re
import time
from dataclasses import dataclass

from bs4 import BeautifulSoup
from app import config


@dataclass
class Course:
    course_id: str
    clazz_id: str
    cpi: str
    name: str


@dataclass
class StudyContext:
    stuenc: str
    work_list_url: str
    final_url: str


def course_key(course):
    return f"{course.course_id}|{course.clazz_id}"


def _course_url(endpoint, course):
    return f"{endpoint}?courseid={course.course_id}&clazzid={course.clazz_id}&cpi={course.cpi}"


def material_page_url(course):
    return _course_url(config.STU_DATALIST, course) + "&ut=s"


def _course_name(div):
    for selector in (".course-name", ".courseName", "h3"):
        el = div.select_one(selector)
        if el and (title := el.get_text(strip=True)):
            return title
    lines = [s.strip() for s in div.get_text("\n").splitlines() if s.strip()]
    return next((a for a, b in zip(lines, lines[1:]) if b.startswith("班级：")), lines[0] if lines else "未知课程")


def fetch_course_list(ses):
    resp = ses.post(config.COURSELISTDATA,
                    data=dict(courseType="1", courseFolderId="0", query="", superstarClass="0"),
                    headers={"Referer": f"{config.MOOC2ANS}/mooc2-ans/visit/interaction"})
    resp.raise_for_status()
    courses, fallback = [], ""
    for div in BeautifulSoup(resp.text, "lxml").select("div.course"):
        cid, clazz = div.select_one("input.courseId"), div.select_one("input.clazzId")
        if cid and clazz:
            cpi = (div.select_one("input.curPersonId") or {}).get("value", "")
            fallback = cpi or fallback
            courses.append(Course(cid.get("value", ""), clazz.get("value", ""), cpi, _course_name(div)))
    for course in courses:
        course.cpi = course.cpi or fallback
    return courses


def open_study_page(ses, course):
    def fetch():
        url = _course_url(config.STUCOURSE_MIDDLE, course) + "&ismooc2=1&v=2"
        resp = ses.get(url, headers={"Referer": config.MOOC2ANS + "/"}, follow_redirects=True)
        resp.raise_for_status()
        final = str(resp.url)
        stu = re.search(r"[?&]enc=([0-9a-f]{32})", final) or re.search(r"stuenc=([0-9a-f]{32})", resp.text)
        if not stu:
            raise ValueError("无法读取课程入口，请刷新课程")
        work = re.search(r'id="workEnc"[^>]*value="([0-9a-f]{32})"', resp.text)
        link = (f"{config.MOOC1}/mooc2/work/list?courseId={course.course_id}&classId={course.clazz_id}"
                f"&cpi={course.cpi}&ut=s&t={now_ms()}&stuenc={stu[1]}&enc={work[1]}") if work else ""
        return StudyContext(stu[1], link, final)

    return ses.shared((course_key(course), "study"), config.STUDY_TTL, fetch)


def now_ms():
    return str(int(time.time() * 1000))
