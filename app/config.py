"""运行目录可写，PyInstaller 包内的 assets 只读。"""
import sys
from pathlib import Path

BASE_DIR = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1])
ASSET_DIR = Path(getattr(sys, "_MEIPASS", None) or BASE_DIR) / "assets"
DATA_DIR = BASE_DIR / "data"
EDGE_PROFILE = DATA_DIR / "edge_profile"
CHROME_PROFILE = DATA_DIR / "chrome_profile"
DB_PATH = DATA_DIR / "mvp.db"
DOWNLOAD_ROOT = BASE_DIR / "downloads"
REPORT_PATH = BASE_DIR / "docs" / "MVP验证报告.md"

LOGIN_PAGE = "https://eitech.mh.chaoxing.com/login"
MOOC1 = "https://mooc1.chaoxing.com"
MOOC2ANS = "https://mooc2-ans.chaoxing.com"

COURSELISTDATA = f"{MOOC2ANS}/mooc2-ans/visit/courselistdata"
STUCOURSE_MIDDLE = f"{MOOC1}/visit/stucoursemiddle"
STU_DATALIST = f"{MOOC2ANS}/mooc2-ans/coursedata/stu-datalist"
DOWNLOAD_DATA = f"{MOOC1}/coursedata/downloadData"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0")
REQUEST_DELAY = (1.0, 3.0)
HTTP_TIMEOUT = 30
LOGIN_TIMEOUT = 300

TARGET_COURSE_NAME = "计算机组成原理"
PAGE_SIZE = 30
PAGES_PARAM = "pages"
MAX_PAGES = 50

STUDY_TTL = 300
LISTING_TTL = 90
