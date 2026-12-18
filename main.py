import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://courses.duytan.edu.vn/"
DISCIPLINE_URL = urljoin(BASE_URL, "Modules/academicprogram/ajax/LoadCourses.aspx")
COURSE_SEARCH_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseResultSearch.aspx")
CLASS_LIST_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseClassResult.aspx")

SEMESTERS = [{
    "semester_id": os.environ.get("SEMESTER_ID", "96"),
    "academic_year": os.environ.get("ACADEMIC_YEAR", "2026-2027"),
    "semester_name": os.environ.get("SEMESTER_NAME", "Học kỳ II"),
}]

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"
REQUEST_DELAY = float(os.environ.get("REQUEST_DELAY", "0.12"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
session = requests.Session()
session.headers.update(HEADERS)


def get_html(url, params=None, timeout=35):
    response = session.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    if not response.text or len(response.text) < 100:
        raise RuntimeError(f"DTU trả về trang rỗng/không hợp lệ: {response.url}")
    return response.text


def worker_request(method, path, *, params=None, payload=None, timeout=90):
    if not WORKER_URL or not SYNC_SECRET:
        raise RuntimeError("Thiếu GitHub Secrets WORKER_URL hoặc SYNC_SECRET.")
    response = session.request(
