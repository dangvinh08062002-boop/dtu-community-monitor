import os
import re
import sys
import time
import requests

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs

BASE_URL = "https://courses.duytan.edu.vn/"
LIST_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseClassResult.aspx")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
}

# Thêm học kỳ khác bằng cách bổ sung một object. course_id và timespan phải
# lấy từ liên kết DTU tương ứng; không mặc định timespan bằng semester_id.
MONITORED_SEMESTERS = [
    {
        "semester_id": "96",
        "academic_year": "2026-2027",
        "semester_name": "Học kỳ II",
        "courses": [
            {"course_code": "CHI414", "course_name": "CHI414", "course_id": "1794", "timespan": "96", "discipline_code": "CHI"},
            {"course_code": "CHI267", "course_name": "CHI267", "course_id": "1818", "timespan": "96", "discipline_code": "CHI"},
        ],
    },
]

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"
session = requests.Session()
session.headers.update(HEADERS)


def clean_cell(cell):
    if cell is None:
        return ""
    for br in cell.find_all("br"):
        br.replace_with(" ")
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()


def extract_class_id(row):
    for link in row.find_all("a", href=True):
        href = link["href"]
        query = parse_qs(urlparse(href).query)
        if query.get("classid"):
            return query["classid"][0]
        match = re.search(r"(?:^|[?&])classid=([^&]+)", href, re.I)
        if match:
            return match.group(1)
    return ""


def parse_seats(cell, class_code):
    raw = clean_cell(cell)
    normalized = raw.casefold()

    # DTU đôi khi hiển thị trạng thái thay vì số lượng. "Hết chỗ" có nghĩa
    # số chỗ còn lại bằng 0, không phải lỗi dữ liệu.
    full_statuses = (
        "hết chỗ",
        "het cho",
        "đã hết chỗ",
        "da het cho",
        "full",
    )
    if any(status in normalized for status in full_statuses):
        return 0

    # Trường hợp website trả về số (ví dụ: 2, 10, ...).
    match = re.search(r"\d+", raw)
    if match:
        return int(match.group(0))

    # Không tự suy đoán với trạng thái chưa biết để tránh đồng bộ sai số liệu.
    raise ValueError(
        f"Không xác định được số chỗ còn lại của {class_code}: {raw!r}. "
        "Cần bổ sung cách diễn giải trạng thái này trước khi đồng bộ."
    )


def parse_class_row(row, course_code):
    cells = row.find_all("td", recursive=False)
    if len(cells) < 12:
        return None
    class_code = clean_cell(cells[1])
    if not class_code:
        return None
    class_id = extract_class_id(row)
    if not class_id:
        raise ValueError(f"Không tìm thấy classid của lớp {class_code}; dừng để tránh đồng bộ thiếu dữ liệu.")
    return {
        "course_code": course_code,
