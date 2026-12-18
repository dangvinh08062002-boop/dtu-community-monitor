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
        method,
        f"{WORKER_URL}{path}",
        params=params,
        json=payload,
        headers={"X-Sync-Secret": SYNC_SECRET, "Content-Type": "application/json"},
        timeout=timeout,
    )
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Worker không trả JSON (HTTP {response.status_code}): {response.text[:500]}")
    if not response.ok or data.get("status") == "error":
        raise RuntimeError(f"Worker lỗi HTTP {response.status_code}: {data}")
    return data


def clean_cell(cell):
    if cell is None:
        return ""
    for br in cell.find_all("br"):
        br.replace_with(" ")
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()


def query_value(href, key):
    query = parse_qs(urlparse(href).query)
    values = query.get(key)
    return values[0] if values else ""


def numeric_query_value(href, key):
    """Read numeric DTU IDs defensively, even if an HTML entity corrupts &timespan."""
    raw = query_value(href, key).strip()
    match = re.match(r"^(\d+)", raw)
    return match.group(1) if match else ""


def get_disciplines():
    html = get_html(DISCIPLINE_URL, {"t": str(int(time.time() * 1000))})
    soup = BeautifulSoup(html, "html.parser")
    select = soup.select_one("select#cboCourse")
    if not select:
        raise RuntimeError("Không tìm thấy select#cboCourse trên LoadCourses.aspx.")
    values = []
    for option in select.select("option[value]"):
        value = option.get("value", "").strip()
        if value and value != "0":
            values.append(value)
    values = sorted(set(values))
    if not values:
        raise RuntimeError("DTU không trả về mã discipline nào; dừng để tránh cập nhật danh mục rỗng.")
    print(f"Số nhóm môn/discipline lấy được: {len(values)}")
    return values


def scrape_full_catalog(semester_id):
    catalog = {}
    disciplines = get_disciplines()
    failures = []

    for index, discipline in enumerate(disciplines, start=1):
        print(f"[{index}/{len(disciplines)}] Đang lấy danh mục {discipline}...")
        html = get_html(COURSE_SEARCH_URL, {
            "discipline": discipline,
            "keyword1": "",
            "hocky": semester_id,
            "t": str(int(time.time() * 1000)),
        })
        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select("tr.lop")
        for row in rows:
            cells = row.find_all("td", recursive=False)
            if len(cells) < 2:
                continue
            code = clean_cell(cells[0]).upper()
            name = clean_cell(cells[1])
            link = row.find("a", href=True)
            if not code or not link:
                continue
            course_id = numeric_query_value(link["href"], "courseid")
            timespan = numeric_query_value(link["href"], "timespan") or str(semester_id)
            if not course_id:
                raise RuntimeError(f"Không tìm thấy courseid cho học phần {code} ({discipline}).")
            item = {
                "course_code": code,
                "course_name": name or code,
                "course_id": course_id,
                "timespan": timespan,
                "discipline_code": discipline,
            }
            previous = catalog.get(code)
            if previous and (previous["course_id"] != course_id or previous["timespan"] != timespan):
                raise RuntimeError(f"Mã học phần {code} có thông tin course_id không nhất quán giữa các discipline.")
            catalog[code] = item
        time.sleep(REQUEST_DELAY)

    if not catalog:
        raise RuntimeError("Không lấy được học phần nào từ CourseResultSearch.aspx; không gửi danh mục rỗng.")
    result = list(catalog.values())
    print(f"Tổng học phần duy nhất: {len(result)}")
    return result


def ensure_catalog(semester):
    status = worker_request("GET", "/sync/targets", params={"semester_id": semester["semester_id"]})
    if status.get("catalog_refresh_required") or FORCE_CATALOG_REFRESH:
        print("Đang làm mới danh mục DTU" + (" (được yêu cầu thủ công)..." if FORCE_CATALOG_REFRESH else " (đã cũ hoặc chưa có)..."))
        catalog = scrape_full_catalog(semester["semester_id"])
        result = worker_request("POST", "/sync/catalog", payload={
            "semester_id": semester["semester_id"],
            "catalog": catalog,
        }, timeout=150)
        print("Đã đồng bộ danh mục:", result)
        status = worker_request("GET", "/sync/targets", params={"semester_id": semester["semester_id"]})
    return status


def parse_seats(cell, class_code):
    raw = clean_cell(cell)
    normalized = raw.lower()
    if any(word in normalized for word in ("hết chỗ", "het cho", "full", "đã đủ", "da du")):
        return 0
    match = re.search(r"\d+", raw)
    if not match:
        raise ValueError(f"Không đọc được số chỗ của lớp {class_code}: {raw!r}")
    return int(match.group(0))


def extract_class_id(row):
    for link in row.find_all("a", href=True):
        value = query_value(link["href"], "classid")
        if value:
            return value
    return ""


def parse_class_row(row, course_code):
    cells = row.find_all("td", recursive=False)
    if len(cells) < 12:
        return None
    # On home_listcoursedetail the first column is the class code/link;
    # the second column is the registration code.
    class_code = clean_cell(cells[0])
    if not class_code:
        return None
    class_id = extract_class_id(row)
    if not class_id:
        raise RuntimeError(f"Không tìm thấy classid của lớp {class_code}; dừng để tránh đồng bộ thiếu dữ liệu.")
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


def scrape_course_classes(course, semester_id):
    params = {
        "p": "home_listcoursedetail",
        "courseid": str(course["course_id"]),
        "timespan": str(course["timespan"]),
        "t": "s",
    }
    html = get_html(CLASS_LIST_URL, params=params)
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("tr.lop")
    if not rows:
        for candidate in soup.select("tr"):
            candidate_cells = candidate.find_all("td", recursive=False)
            has_class_link = any("classid" in (a.get("href") or "").lower()
                                 for a in candidate.find_all("a", href=True))
            if len(candidate_cells) >= 12 and has_class_link:
                rows.append(candidate)
    if not rows:
        title = clean_cell(soup.title) if soup.title else "không có tiêu đề"
        raise RuntimeError(
            f"Không tìm thấy dòng lớp của {course['course_code']} trên trang chi tiết DTU "
            f"(tiêu đề: {title[:100]})."
        )
    classes, seen = [], set()
    for row in rows:
        item = parse_class_row(row, course["course_code"])
        if not item:
            continue
        if item["class_code"] in seen:
            raise RuntimeError(f"Mã lớp bị trùng trong {course['course_code']}: {item['class_code']}")
        seen.add(item["class_code"])
        classes.append(item)
    print(f"{course['course_code']}: lấy được {len(classes)} lớp")
    return classes


def sync_class_batches(semester, classes):
    if not classes:
        result = worker_request("POST", "/sync/classes", payload={
            "semester_id": semester["semester_id"],
            "academic_year": semester["academic_year"],
            "semester_name": semester["semester_name"],
            "baseline": BASELINE,
            "classes": [],
        })
        print("Không có lớp thuộc các môn đang theo dõi:", result)
        return

    total_sent = 0
    for start in range(0, len(classes), 500):
        batch = classes[start:start + 500]
        result = worker_request("POST", "/sync/classes", payload={
            "semester_id": semester["semester_id"],
            "academic_year": semester["academic_year"],
            "semester_name": semester["semester_name"],
            "baseline": BASELINE,
            "classes": batch,
        }, timeout=150)
        total_sent += len(batch)
        print(f"Đã đồng bộ {total_sent}/{len(classes)} lớp:", result)


def run_semester(semester):
    print(f"\n===== {semester['academic_year']} – {semester['semester_name']} ({semester['semester_id']}) =====")
    target_data = ensure_catalog(semester)
    # Defensively deduplicate course targets. Different subscription paths may
    # return the same course more than once (including whitespace/case variants).
    raw_targets = target_data.get("targets", [])
    targets_by_code = {}
    for course in raw_targets:
        code = re.sub(r"\s+", "", str(course.get("course_code", ""))).upper()
        if not code:
            continue
        if code not in targets_by_code:
            targets_by_code[code] = course
        else:
            old = targets_by_code[code]
            if (str(old.get("course_id")) != str(course.get("course_id")) or
                    str(old.get("timespan")) != str(course.get("timespan"))):
                raise RuntimeError(f"Học phần {code} bị trùng nhưng course_id/timespan không nhất quán; cần kiểm tra danh mục.")
    targets = list(targets_by_code.values())
    print(f"Số học phần có người theo dõi: {len(targets)} (đã loại {len(raw_targets) - len(targets)} mục trùng)")
    if not targets:
        print("Chưa có học phần nào được theo dõi; bỏ qua việc quét lớp.")
        return

    classes = []
    for index, course in enumerate(targets, start=1):
        if not course.get("course_id") or not course.get("timespan"):
            raise RuntimeError(f"Thiếu course_id/timespan của {course.get('course_code')}; cần làm mới danh mục.")
        print(f"[{index}/{len(targets)}] Quét {course['course_code']}...")
        classes.extend(scrape_course_classes(course, semester["semester_id"]))
        time.sleep(REQUEST_DELAY)

    # A class may appear again if the same course target was returned by
    # multiple subscription sources. Keep one record per class code per term.
    unique_classes = {}
    for item in classes:
        key = re.sub(r"\s+", "", str(item.get("class_code", ""))).upper()
        if not key:
            raise RuntimeError("Có bản ghi lớp không có class_code; dừng đồng bộ.")
        if key in unique_classes:
            previous = unique_classes[key]
            if previous != item:
                raise RuntimeError(f"Mã lớp {item['class_code']} xuất hiện nhiều lần nhưng dữ liệu khác nhau; dừng để tránh ghi sai.")
            continue
        unique_classes[key] = item
    classes = list(unique_classes.values())
    print(f"Tổng số lớp thu thập được: {len(classes)} (đã loại lớp trùng nếu có)")
    sync_class_batches(semester, classes)


def main():
    if not WORKER_URL or not SYNC_SECRET:
        raise RuntimeError("Cần cấu hình GitHub Secrets WORKER_URL và SYNC_SECRET.")
    for semester in SEMESTERS:
        run_semester(semester)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("\nLỖI:", exc)
        sys.exit(1)
