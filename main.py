import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://courses.duytan.edu.vn/"
LOAD_DISCIPLINES_URL = urljoin(BASE_URL, "Modules/academicprogram/ajax/LoadCourses.aspx")
COURSE_SEARCH_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseResultSearch.aspx")
CLASS_LIST_URL = urljoin(BASE_URL, "Modules/academicprogram/CourseClassResult.aspx")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Semester 96 is the currently configured semester. Keep the metadata here;
# course data is discovered dynamically from DTU instead of hard-coding CHI414/CHI267.
SEMESTERS = [{
    "semester_id": os.environ.get("SEMESTER_ID", "96"),
    "academic_year": os.environ.get("ACADEMIC_YEAR", "2026-2027"),
    "semester_name": os.environ.get("SEMESTER_NAME", "Học kỳ II"),
}]

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"
FORCE_CATALOG_REFRESH = os.environ.get("FORCE_CATALOG_REFRESH", "false").lower() == "true"
REQUEST_DELAY = float(os.environ.get("REQUEST_DELAY", "0.15"))
MAX_COURSES = int(os.environ.get("MAX_COURSES", "3000"))
MAX_CLASSES = int(os.environ.get("MAX_CLASSES", "500"))

session = requests.Session()
session.headers.update(HEADERS)


def get_page(url, params=None, timeout=40):
    last_error = None
    for attempt in range(3):
        try:
            response = session.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            if not response.text.strip():
                raise RuntimeError(f"DTU trả về nội dung rỗng: {response.url}")
            return response
        except requests.RequestException as exc:
            last_error = exc
            print(f"Lỗi truy cập DTU lần {attempt + 1}/3: {exc}")
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Không thể truy cập DTU sau 3 lần thử: {last_error}")


def clean_cell(cell):
    if cell is None:
        return ""
    for br in cell.find_all("br"):
        br.replace_with(" ")
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()


def extract_query_value(href, key):
    """Read query parameters while repairing the HTML5 legacy &times entity.

    BeautifulSoup decodes an unescaped ``&timespan`` in an href as the
    multiplication sign, producing ``courseid=1818×pan=96``.  Recover the
    original course id (and timespan, if requested) before returning values.
    """
    params = parse_qs(urlparse(str(href)).query, keep_blank_values=True)
    values = params.get(key, [""])
    value = values[0] if values else ""

    malformed = re.fullmatch(r"(\d+)×pan=(\d+)", value)
    if malformed:
        if key == "courseid":
            return malformed.group(1)
        if key == "timespan":
            return malformed.group(2)

    # Be defensive if the malformed token appears in the courseid parameter
    # while callers ask for timespan and no separate timespan was parsed.
    if key == "timespan" and not value:
        course_values = params.get("courseid", [""])
        course_value = course_values[0] if course_values else ""
        malformed_course = re.fullmatch(r"(\d+)×pan=(\d+)", course_value)
        if malformed_course:
            return malformed_course.group(2)

    return value


def discover_disciplines():
    print("Đang tải danh sách nhóm học phần từ LoadCourses.aspx...")
    response = get_page(LOAD_DISCIPLINES_URL, params={"t": str(int(time.time() * 1000))})
    soup = BeautifulSoup(response.text, "html.parser")
    select = soup.select_one("select#cboCourse")
    if not select:
        raise RuntimeError("Không tìm thấy select#cboCourse trong LoadCourses.aspx; dừng để tránh catalog rỗng.")

    codes = []
    for option in select.find_all("option"):
        value = (option.get("value") or "").strip()
        if not value or value == "0":
            continue
        if value not in codes:
            codes.append(value)
    if not codes:
        raise RuntimeError("LoadCourses.aspx không trả về nhóm học phần nào.")
    print(f"Tìm thấy {len(codes)} nhóm học phần.")
    return codes


def discover_catalog(semester_id):
    disciplines = discover_disciplines()
    catalog_by_code = {}
    failed = []

    for index, discipline in enumerate(disciplines, start=1):
        print(f"[{index}/{len(disciplines)}] Đang lấy danh mục nhóm {discipline}...")
        params = {
            "discipline": discipline,
            "keyword1": "",
            "hocky": str(semester_id),
            "t": str(int(time.time() * 1000)),
        }
        try:
            response = get_page(COURSE_SEARCH_URL, params=params)
            soup = BeautifulSoup(response.text, "html.parser")
            rows = soup.select("tr.lop")
            for row in rows:
                cells = row.find_all("td", recursive=False)
                if len(cells) < 2:
                    continue
                links = row.find_all("a", href=True)
                course_link = None
                for link in links:
                    href = link.get("href", "")
                    if extract_query_value(href, "courseid"):
                        course_link = link
                        break
                if not course_link:
                    continue
                href = course_link["href"]
                course_id = extract_query_value(href, "courseid")
                timespan = extract_query_value(href, "timespan") or str(semester_id)
                course_code = clean_cell(cells[0]).upper()
                course_name = clean_cell(cells[1])
                if not course_code or not course_id:
                    continue
                item = {
                    "course_code": course_code,
                    "course_name": course_name or course_code,
                    "course_id": str(course_id),
                    "timespan": str(timespan),
                    "discipline_code": discipline,
                }
                previous = catalog_by_code.get(course_code)
                if previous and (previous["course_id"] != item["course_id"] or previous["timespan"] != item["timespan"]):
                    raise RuntimeError(f"Mã học phần {course_code} có thông tin course_id không nhất quán giữa các nhóm.")
                catalog_by_code[course_code] = item
            time.sleep(REQUEST_DELAY)
        except Exception as exc:
            failed.append(f"{discipline}: {exc}")
            print("Không lấy được nhóm", discipline, "-", exc)

    # Never publish a partial catalog: an inaccessible discipline could otherwise
    # make courses disappear from the selectable list or leave it misleadingly incomplete.
    if failed:
        raise RuntimeError("Không thể hoàn tất danh mục tất cả nhóm học phần:\n" + "\n".join(failed))
    catalog = sorted(catalog_by_code.values(), key=lambda item: item["course_code"])
    if not catalog:
        raise RuntimeError("Không tìm thấy học phần nào trong CourseResultSearch.aspx.")
    if len(catalog) > MAX_COURSES:
        raise RuntimeError(f"Danh mục có {len(catalog)} học phần, vượt giới hạn cấu hình {MAX_COURSES}.")
    print(f"Tổng cộng tìm thấy {len(catalog)} học phần.")
    return catalog


def worker_headers():
    if not WORKER_URL:
        raise RuntimeError("Thiếu GitHub Secret WORKER_URL.")
    if not SYNC_SECRET:
        raise RuntimeError("Thiếu GitHub Secret SYNC_SECRET.")
    return {"Content-Type": "application/json", "X-Sync-Secret": SYNC_SECRET}


def worker_get_targets(semester_id):
    response = requests.get(
        f"{WORKER_URL}/sync/targets",
        params={"semester_id": str(semester_id)},
        headers=worker_headers(),
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(f"Worker không trả về danh sách mục tiêu hợp lệ: {data}")
    return data


def publish_catalog(semester, catalog):
    payload = {"semester_id": str(semester["semester_id"]), "catalog": catalog}
    response = requests.post(
        f"{WORKER_URL}/sync/catalog",
        json=payload,
        headers=worker_headers(),
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "success":
        raise RuntimeError(f"Worker từ chối đồng bộ catalog: {data}")
    print("Đã đồng bộ danh mục:", data)


def parse_class_id(row):
    for link in row.find_all("a", href=True):
        value = extract_query_value(link["href"], "classid")
        if value:
            return value
    return ""


def parse_seats(cell, class_code):
    raw = clean_cell(cell)
    lowered = raw.lower()
    if any(term in lowered for term in ("hết chỗ", "đã hết", "full", "đủ số lượng")):
        return 0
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
    class_id = parse_class_id(row)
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
    print(f"Đang quét {course['course_code']} – {course.get('course_name', '')}")
    params = {
        "courseid": course["course_id"],
        "semesterid": str(semester_id),
        "timespan": course["timespan"],
        "t": str(int(time.time() * 1000)),
    }
    response = get_page(CLASS_LIST_URL, params=params)
    soup = BeautifulSoup(response.text, "html.parser")
    rows = soup.select("tr.lop")
    classes, seen = [], set()
    skipped_rows = 0
    for row in rows:
        item = parse_class_row(row, course["course_code"])
        if not item:
            skipped_rows += 1
            continue
        if item["class_code"] in seen:
            raise ValueError(f"Mã lớp bị trùng trong {course['course_code']}: {item['class_code']}")
        seen.add(item["class_code"])
        classes.append(item)

    print(f"  HTTP: {response.status_code}; HTML: {len(response.text)} ký tự; tr.lop: {len(rows)}; lớp hợp lệ: {len(classes)}; dòng bị bỏ qua: {skipped_rows}.")
    if not classes:
        title = clean_cell(soup.title) if soup.title else "(không có title)"
        page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:700]
        html_preview = re.sub(r"\s+", " ", response.text[:1200])
        raise RuntimeError(
            f"{course['course_code']}: DTU trả về 0 lớp hợp lệ; không xác nhận hoàn tất và không xóa yêu cầu tra cứu. "
            f"URL={response.url!r}; title={title!r}; tr.lop={len(rows)}; "
            f"text_preview={page_text!r}; html_preview={html_preview!r}"
        )
    return classes


def send_classes(semester, classes, completed_courses):
    # Worker accepts at most 500 class rows per request. Split large full-course
    # lookups into safe batches and acknowledge completed courses only in the
    # final batch so a failed partial upload remains queued for retry.
    chunks = [classes[i:i + MAX_CLASSES] for i in range(0, len(classes), MAX_CLASSES)] or [[]]
    for index, chunk in enumerate(chunks, start=1):
        final_chunk = index == len(chunks)
        payload = {
            "baseline": BASELINE,
            "semester_id": str(semester["semester_id"]),
            "academic_year": semester["academic_year"],
            "semester_name": semester["semester_name"],
            "classes": chunk,
            "completed_courses": completed_courses if final_chunk else [],
        }
        response = requests.post(
            f"{WORKER_URL}/sync/classes",
            json=payload,
            headers=worker_headers(),
            timeout=180,
        )
        print(f"HTTP status đồng bộ lớp (batch {index}/{len(chunks)}):", response.status_code)
        try:
            result = response.json()
        except ValueError:
            raise RuntimeError("Worker không trả JSON: " + response.text[:500])
        print("KẾT QUẢ ĐỒNG BỘ LỚP:", result)
        response.raise_for_status()
        if result.get("status") != "success":
            raise RuntimeError(f"Worker báo lỗi khi đồng bộ lớp: {result}")


def run_semester(semester):
    semester_id = str(semester["semester_id"])
    print(f"\n===== {semester['academic_year']} – {semester['semester_name']} ({semester_id}) =====")

    # The Worker marks the catalog stale after 24 hours. Refresh all DTU
    # disciplines only when required, but always refresh the active scrape targets.
    targets_state = worker_get_targets(semester_id)
    if FORCE_CATALOG_REFRESH or targets_state.get("catalog_refresh_required"):
        print("Bắt đầu tự động cập nhật toàn bộ học phần DTU (ép làm mới hoặc danh mục đã cũ).")
        catalog = discover_catalog(semester_id)
        publish_catalog(semester, catalog)
        targets_state = worker_get_targets(semester_id)
    else:
        print("Danh mục học phần còn mới; không cần quét lại toàn bộ danh mục.")

    targets = targets_state.get("targets") or []
    print(f"Số học phần cần quét (theo dõi + yêu cầu tra cứu): {len(targets)}")
    if not targets:
        print("Danh mục đã sẵn sàng. Hiện không có học phần nào cần quét lớp.")
        return

    all_classes = []
    completed_courses = []
    failed_courses = []
    for index, course in enumerate(targets, start=1):
        print(f"[{index}/{len(targets)}]", end=" ")
        try:
            classes = get_course_classes(course, semester_id)
            all_classes.extend(classes)
            # A course is acknowledged only after at least one valid class row
            # has been parsed. Zero-row/invalid pages stay queued for retry.
            completed_courses.append(course["course_code"])
        except Exception as exc:
            failed_courses.append((course.get("course_code", "?"), str(exc)))
            print(f"  LỖI – giữ học phần trong hàng đợi để thử lại: {exc}")
        time.sleep(REQUEST_DELAY)

    print("Tổng số lớp thu thập được:", len(all_classes))
    print("Số học phần đã quét thành công:", len(completed_courses))
    print("Số học phần cần thử lại:", len(failed_courses))

    # Never send an empty success payload: it could create a misleading sync run.
    if completed_courses:
        send_classes(semester, all_classes, completed_courses)
    else:
        print("Không có học phần nào thu được dữ liệu lớp hợp lệ; không gửi dữ liệu rỗng lên Worker.")

    if failed_courses:
        print("CÁC HỌC PHẦN CHƯA HOÀN TẤT:")
        for code, reason in failed_courses:
            print(f"- {code}: {reason}")


def main():
    print("========================================")
    print("       DTU COMMUNITY MONITOR")
    print("========================================")
    print("Baseline:", BASELINE)
    for semester in SEMESTERS:
        run_semester(semester)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("\nLỖI:", error)
        sys.exit(1)
