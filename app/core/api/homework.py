from dataclasses import dataclass

from bs4 import BeautifulSoup
from app import config
from app.utils import clean_text


@dataclass
class Homework:
    title: str
    status: str
    time_text: str
    task_url: str


def fetch_homework(ses, work_list_url):
    if not work_list_url:
        return []
    resp = ses.get(work_list_url, headers={"Referer": config.MOOC2ANS + "/"})
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    def field(row, selector):
        el = row.select_one(selector)
        return clean_text(el.get_text()) if el else ""

    return [Homework(field(row, "p.overHidden2"), field(row, "p.status"), field(row, "div.time"), row["data"])
            for row in soup.select('li[data*="/work/task"]')]
