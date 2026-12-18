import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse, parse_qs

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://courses.duytan.edu.vn/"
DISCIPLINE_URL = urljoin(BASE_URL, "Modules/academicprogram/ajax/LoadCourses.aspx")
COURSE_SEARCH_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseResultSearch.aspx")
CLASS_LIST_URL = urljoin(BASE_URL, "Sites/Home_ChuongTrinhDaoTao.aspx")

SEMESTERS = [{
    "semester_id": os.environ.get("SEMESTER_ID", "96"),
    "academic_year": os.environ.get("ACADEMIC_YEAR", "2026-2027"),
    "semester_name": os.environ.get("SEMESTER_NAME", "Học kỳ II"),
}]

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"
REQUEST_DELAY = float(os.environ.get("REQUEST_DELAY", "0.12"))
FORCE_CATALOG_REFRESH = os.environ.get("FORCE_CATALOG_REFRESH", "false").lower() == "true"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
session = requests.Session()
dtu_retries = Retry(
    total=5,
    connect=5,
    read=2,
    status=3,
    backoff_factor=1.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    raise_on_status=False,
)
session.mount("https://", HTTPAdapter(max_retries=dtu_retries))
