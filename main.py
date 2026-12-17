
import os
import re
import sys
import time
import requests

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs


# ============================================================
# 1. CAU HINH
# ============================================================

BASE_URL = "https://courses.duytan.edu.vn/"
LIST_URL = urljoin(
    BASE_URL,
    "Modules/academicprogram/CourseClassResult.aspx"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    )
}

MONITORED_SEMESTERS = [
    {
        "semester_id": "96",
        "academic_year": "2026-2027",
        "semester_name": "Học kỳ II",
        "courses": [
            {
                "course_code": "CHI414",
                "course_name": "CHI414",
                "course_id": "1794",
                "timespan": "96",
                "discipline_code": "CHI",
            },
            {
                "course_code": "CHI267",
                "course_name": "CHI267",
                "course_id": "1818",
                "timespan": "96",
                "discipline_code": "CHI",
            },
        ],
    },
]

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# 2. CAC HAM XU LY DU LIEU
# ============================================================

def clean_cell(cell):
    if cell is None:
        return ""

    for br in cell.find_all("br"):
        br.replace_with(" ")

    return re.sub(
        r"\s+",
        " ",
        cell.get_text(" ", strip=True)
    ).strip()


def extract_class_id(row):
    for link in row.find_all("a", href=True):
        href = link["href"]

        query = parse_qs(urlparse(href).query)

        if query.get("classid"):
            return query["classid"][0]

        match = re.search(
            r"(?:^|[?&])classid=([^&]+)",
            href,
            re.I
        )

        if match:
            return match.group(1)

    return ""


def parse_seats(cell, class_code):
    raw = clean_cell(cell)
    normalized = raw.casefold()

    full_statuses = (
        "hết chỗ",
        "het cho",
        "đã hết chỗ",
        "da het cho",
        "full",
    )

    if any(status in normalized for status in full_statuses):
        return 0

    match = re.search(r"\d+", raw)

    if match:
        return int(match.group(0))

    raise ValueError(
        f"Không xác định được số chỗ còn lại của "
        f"{class_code}: {raw!r}"
    )


# ============================================================
# 3. DOC THONG TIN MOT LOP
# ============================================================

def parse_class_row(row, course_code):
    cells = row.find_all("td", recursive=False)

    if len(cells) < 12:
        return None

    class_code = clean_cell(cells[1])

    if not class_code:
        return None

    class_id = extract_class_id(row)

    if not class_id:
        raise ValueError(
            f"Không tìm thấy classid của lớp {class_code}"
        )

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


# ============================================================
# 4. LAY DANH SACH LOP CUA MOT HOC PHAN
# ============================================================

def get_course_classes(course, semester_id):
    course_code = course["course_code"]

    print(
        f"\nĐang lấy danh sách lớp {course_code} "
        f"– học kỳ {semester_id}...",
        flush=True
    )

    params = {
        "courseid": course["course_id"],
        "semesterid": semester_id,
        "timespan": course["timespan"],
        "t": str(int(time.time() * 1000)),
    }

    response = session.get(
        LIST_URL,
        params=params,
        timeout=40
    )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    rows = soup.select("tr.lop")

    print(
        f"Tìm thấy {len(rows)} dòng lớp trong {course_code}",
        flush=True
    )

    classes = []
    seen = set()

    for row in rows:
        item = parse_class_row(row, course_code)

        if not item:
            continue

        class_code = item["class_code"]

        if class_code in seen:
            raise ValueError(
                f"Mã lớp bị trùng trong {course_code}: "
                f"{class_code}"
            )

        seen.add(class_code)
        classes.append(item)

        print(
            f"{class_code} | "
            f"{item['teacher_name']} | "
            f"Còn {item['available_seats']} chỗ",
            flush=True
        )

    return classes


# ============================================================
# 5. THU THAP DU LIEU CUA MOT HOC KY
# ============================================================

def scrape_semester(semester):
    catalog = []
    all_classes = []

    for course in semester["courses"]:
        catalog.append({
            "course_code": course["course_code"],
            "course_name": (
                course.get("course_name")
                or course["course_code"]
            ),
            "course_id": str(course["course_id"]),
            "timespan": str(course["timespan"]),
            "discipline_code": course.get(
                "discipline_code",
                ""
            ),
        })

        course_classes = get_course_classes(
            course,
            str(semester["semester_id"])
        )

        all_classes.extend(course_classes)

        time.sleep(0.25)

    if not catalog:
        raise RuntimeError(
            f"Chưa cấu hình học phần cho học kỳ "
            f"{semester['semester_id']}."
        )

    if not all_classes:
        raise RuntimeError(
            f"Không có lớp nào trong học kỳ "
            f"{semester['semester_id']}. "
            "Không gửi dữ liệu rỗng lên Worker."
        )

    if len(all_classes) > 500:
        raise RuntimeError(
            f"Có {len(all_classes)} lớp, vượt giới hạn "
            "500 lớp mỗi lượt của Worker."
        )

    return catalog, all_classes


# ============================================================
# 6. GUI DU LIEU LEN CLOUDFLARE WORKER
# ============================================================

def send_to_worker(semester, catalog, classes):
    if not WORKER_URL:
        raise RuntimeError(
            "Thiếu GitHub Secret WORKER_URL."
        )

    if not SYNC_SECRET:
        raise RuntimeError(
            "Thiếu GitHub Secret SYNC_SECRET."
        )

    payload = {
        "baseline": BASELINE,
        "semester_id": str(semester["semester_id"]),
        "academic_year": semester["academic_year"],
        "semester_name": semester["semester_name"],
        "catalog": catalog,
        "classes": classes,
    }

    print(
        "\nĐang gửi dữ liệu lên Cloudflare Worker...",
        flush=True
    )

    response = requests.post(
        f"{WORKER_URL}/sync/classes",
        json=payload,
        headers={
            "Content-Type": "application/json",
            "X-Sync-Secret": SYNC_SECRET,
        },
        timeout=120,
    )

    print(
        "HTTP status:",
        response.status_code,
        flush=True
    )

    try:
        result = response.json()
    except ValueError:
        raise RuntimeError(
            "Worker không trả về JSON: "
            + response.text[:500]
        )

    print("\nKẾT QUẢ ĐỒNG BỘ:", flush=True)
    print(result, flush=True)

    response.raise_for_status()

    if not isinstance(result, dict):
        raise RuntimeError(
            "Worker trả về dữ liệu không đúng định dạng."
        )

    if result.get("status") != "success":
        raise RuntimeError(
            "Worker báo lỗi: " + str(result)
        )

    return result


# ============================================================
# 7. HAM CHAY CHINH
# ============================================================

def main():
    print("=" * 45, flush=True)
    print("       DTU COMMUNITY MONITOR", flush=True)
    print("=" * 45, flush=True)

    print(
        "Chế độ khởi tạo dữ liệu:",
        BASELINE,
        flush=True
    )

    if not MONITORED_SEMESTERS:
        raise RuntimeError(
            "Chưa cấu hình học kỳ cần theo dõi."
        )

    total_classes = 0

    for semester in MONITORED_SEMESTERS:
        print(
            f"\n===== {semester['academic_year']} – "
            f"{semester['semester_name']} "
            f"({semester['semester_id']}) =====",
            flush=True
        )

        catalog, classes = scrape_semester(semester)

        print(
            f"\nTổng số lớp thu thập được: {len(classes)}",
            flush=True
        )

        result = send_to_worker(
            semester,
            catalog,
            classes
        )

        total_classes += len(classes)

        print(
            f"\nĐã đồng bộ xong học kỳ "
            f"{semester['semester_id']}.",
            flush=True
        )

    print("\n" + "=" * 45, flush=True)
    print("HOÀN TẤT TẤT CẢ HỌC KỲ!", flush=True)
    print(
        f"Tổng số lớp đã gửi: {total_classes}",
        flush=True
    )
    print("=" * 45, flush=True)


# ============================================================
# 8. KHOI DONG CHUONG TRINH
# ============================================================

if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        print(
            "\nLỖI:",
            error,
            flush=True
        )
        sys.exit(1)
