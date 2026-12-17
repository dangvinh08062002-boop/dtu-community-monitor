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
    match = re.search(r"\d+", raw)
    if not match:
        raise ValueError(f"Không đọc được số chỗ còn lại của {class_code}: {raw!r}")
    return int(match.group(0))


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
        "class_code": class_code,
        "class_id": class_id,
        "class_name": clean_cell(cells[0]),
        "class_type": clean_cell(cells[2]),
        "available_seats": parse_seats(cells[3], class_code),
        "registration_deadline": clean_cell(cells[4]),
        "study_weeks": clean_cell(cells[5]),
        "schedule": clean_cell(cells[6]),
        "room": clean_cell(cells[7]),
        "location": clean_cell(cells[8]),
        "teacher_name": clean_cell(cells[9]),
        "registration_status": clean_cell(cells[10]),
        "implementation_status": clean_cell(cells[11]),
    }


def get_course_classes(course, semester_id):
    print(f"\nĐang lấy danh sách lớp {course['course_code']} – học kỳ {semester_id}...")
    params = {
        "courseid": course["course_id"],
        "semesterid": semester_id,
        "timespan": course["timespan"],
        "t": str(int(time.time() * 1000)),
    }
    response = session.get(LIST_URL, params=params, timeout=40)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    rows = soup.select("tr.lop")
    print(f"Tìm thấy {len(rows)} dòng lớp trong {course['course_code']}")
    classes, seen = [], set()
    for row in rows:
        item = parse_class_row(row, course["course_code"])
        if not item:
            continue
        if item["class_code"] in seen:
            raise ValueError(f"Mã lớp bị trùng trong {course['course_code']}: {item['class_code']}")
        seen.add(item["class_code"])
        classes.append(item)
        print(f"{item['class_code']} | {item['teacher_name']} | Còn {item['available_seats']} chỗ")
    return classes


def scrape_semester(semester):
    catalog, all_classes = [], []
    for course in semester["courses"]:
        catalog.append({
            "course_code": course["course_code"],
            "course_name": course.get("course_name") or course["course_code"],
            "course_id": str(course["course_id"]),
            "timespan": str(course["timespan"]),
            "discipline_code": course.get("discipline_code", ""),
        })
        all_classes.extend(get_course_classes(course, str(semester["semester_id"])))
        time.sleep(0.25)
    if not catalog:
        raise RuntimeError(f"Chưa cấu hình học phần cho học kỳ {semester['semester_id']}.")
    if not all_classes:
        raise RuntimeError(
            f"Không có lớp nào trong học kỳ {semester['semester_id']}. Worker hiện yêu cầu ít nhất một lớp; "
            "không gửi payload rỗng để tránh ghi nhận nhầm dữ liệu."
        )
    if len(all_classes) > 500:
        raise RuntimeError(f"Có {len(all_classes)} lớp, vượt giới hạn 500 lớp/lượt của Worker.")
    return catalog, all_classes


def send_to_worker(semester, catalog, classes):
    if not WORKER_URL:
        raise RuntimeError("Thiếu GitHub Secret WORKER_URL.")
    if not SYNC_SECRET:
        raise RuntimeError("Thiếu GitHub Secret SYNC_SECRET.")
    payload = {
        "baseline": BASELINE,
        "semester_id": str(semester["semester_id"]),
        "academic_year": semester["academic_year"],
        "semester_name": semester["semester_name"],
        "catalog": catalog,
        "classes": classes,
    }
    response = requests.post(
        f"{WORKER_URL}/sync/classes",
        json=payload,
        headers={"Content-Type": "application/json", "X-Sync-Secret": SYNC_SECRET},
        timeout=120,
    )
    print("HTTP status:", response.status_code)
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Worker không trả về JSON: " + response.text[:500])
    print("KẾT QUẢ ĐỒNG BỘ:")
    print(result)
    response.raise_for_status()
    if result.get("status") != "success":
        raise RuntimeError("Worker báo lỗi: " + str(result))


def main():
    print("========================================")
    print("       DTU COMMUNITY MONITOR")
    print("========================================")
    print("Chế độ khởi tạo dữ liệu:", BASELINE)
    if not MONITORED_SEMESTERS:
        raise RuntimeError("Chưa cấu hình học kỳ nào trong MONITORED_SEMESTERS.")
    for semester in MONITORED_SEMESTERS:
        print(f"\n===== {semester['academic_year']} – {semester['semester_name']} ({semester['semester_id']}) =====")
        catalog, classes = scrape_semester(semester)
        print("Tổng số học phần trong catalog:", len(catalog))
        print("Tổng số lớp lấy được:", len(classes))
        send_to_worker(semester, catalog, classes)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("\nLỖI:", error)
        sys.exit(1)
