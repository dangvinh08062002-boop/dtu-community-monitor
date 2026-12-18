import os
import re
import sys
import time
from datetime import datetime, timezone
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://courses.duytan.edu.vn/Sites/Home_ChuongTrinhDaoTao.aspx"
WORKER_URL = os.environ["WORKER_URL"].rstrip("/")
SYNC_SECRET = os.environ["SYNC_SECRET"]
LOOKUP_ID = os.environ["LOOKUP_ID"]
LOOKUP_TYPE = os.environ.get("LOOKUP_TYPE", "seats").strip().lower()
SEMESTER_ID = os.environ["SEMESTER_ID"]
COURSE_CODE = os.environ["COURSE_CODE"]
COURSE_ID = os.environ["COURSE_ID"]
TIMESPAN = os.environ["TIMESPAN"]
TEACHER_NAME = os.environ.get("TEACHER_NAME", "").strip()

session = requests.Session()
# DTU occasionally has short DNS/network interruptions from GitHub-hosted runners.
# Retry GET only; callback POSTs are deliberately not retried to avoid duplicate handling.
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
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Referer": "https://courses.duytan.edu.vn/Modules/academicprogram/CourseResultSearch.aspx",
})
