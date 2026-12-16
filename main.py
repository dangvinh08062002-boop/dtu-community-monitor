
import os
import re
import sys
import time
import requests

from bs4 import BeautifulSoup
from urllib.parse import urlparse, parse_qs


# =====================================================
# 1. CẤU HÌNH
# =====================================================

LIST_URL = (
    "https://courses.duytan.edu.vn/"
    "Modules/academicprogram/CourseClassResult.aspx"
)

DETAIL_URL = (
    "https://courses.duytan.edu.vn/"
    "Sites/Home_ChuongTrinhDaoTao.aspx"
)

COURSES = {
    "1794": "CHI414",
    "1818": "CHI267"
}

SEMESTER_ID = "96"
TIMESPAN = "96"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
}

WORKER_URL = os.environ.get("WORKER_URL", "").rstrip("/")
SYNC_SECRET = os.environ.get("SYNC_SECRET", "")
BASELINE = os.environ.get("BASELINE", "false").lower() == "true"


# =====================================================
# 2. KHỞI TẠO SESSION
# =====================================================

session = requests.Session()
session.headers.update(HEADERS)


# =====================================================
# 3. LẤY DANH SÁCH LỚP CỦA MỘT HỌC PHẦN
# =====================================================

def get_course_classes(course_id, course_code):
    print(f"\nĐang lấy danh sách lớp {course_code}...")

    params = {
        "courseid": course_id,
        "semesterid": SEMESTER_ID,
        "timespan": TIMESPAN,
        "t": str(int(time.time() * 1000))
    }

    response = session.get(
        LIST_URL,
        params=params,
        timeout=30
    )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    rows = soup.find_all("tr", class_="lop")

    print(f"Tìm thấy {len(rows)} dòng lớp trong {course_code}")

    classes = {}

    for row in rows:
        cells = row.find_all("td")

        if len(cells) < 10:
            continue

        class_code = cells[1].get_text(" ", strip=True).strip()
        teacher = cells[9].get_text(" ", strip=True).strip()

        if not class_code:
            continue

        link = row.find("a", href=True)

        if not link:
            print(f"Bỏ qua {class_code}: không tìm thấy liên kết chi tiết")
            continue

        match = re.search(
            r"classid=([^&]+)",
            link["href"],
            re.I
        )

        if not match:
            print(f"Bỏ qua {class_code}: không tìm thấy classid")
            continue

        class_id = match.group(1)

        classes[class_code] = {
            "class_id": class_id,
            "course_code": course_code,
            "teacher_name": teacher
        }

    return classes


# =====================================================
# 4. LẤY SỐ CHỖ TRỐNG CỦA MỘT LỚP
# =====================================================

def get_available_seats(class_id):
    params = {
        "p": "home_listclassdetail",
        "timespan": TIMESPAN,
        "semesterid": SEMESTER_ID,
        "classid": class_id,
        "academicleveltypeid": "",
        "curriculumid": ""
    }

    response = session.get(
        DETAIL_URL,
        params=params,
        timeout=30
    )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    page_text = soup.get_text(" ", strip=True)

    match = re.search(
        r"Còn\s*trống\s*:\s*(\d+)",
        page_text,
        re.I
    )

    if not match:
        raise ValueError(
            f"Không đọc được số chỗ trống của classid={class_id}. "
            "Dừng đồng bộ để tránh gửi dữ liệu sai."
        )

    return int(match.group(1))


# =====================================================
# 5. LẤY TOÀN BỘ DỮ LIỆU
# =====================================================

def scrape_all_classes():
    all_classes = []

    for course_id, course_code in COURSES.items():
        course_classes = get_course_classes(
            course_id,
            course_code
        )

        if not course_classes:
            raise RuntimeError(
                f"Không tìm thấy lớp nào của {course_code}. "
                "Dừng để tránh đồng bộ dữ liệu trống."
            )

        for class_code, info in course_classes.items():
            print(f"Đang kiểm tra {class_code}...")

            seats = get_available_seats(info["class_id"])

            item = {
                "course_code": info["course_code"],
                "class_code": class_code,
                "teacher_name": info["teacher_name"],
                "available_seats": seats
            }

            all_classes.append(item)

            print(
                f"{class_code} | "
                f"{info['teacher_name']} | "
                f"Còn {seats} chỗ"
            )

            # Giảm tải cho website DTU
            time.sleep(0.25)

    if not all_classes:
        raise RuntimeError("Không lấy được dữ liệu lớp học nào.")

    return all_classes


# =====================================================
# 6. GỬI DỮ LIỆU LÊN CLOUDFLARE WORKER
# =====================================================

def send_to_worker(classes):
    if not WORKER_URL:
        raise RuntimeError("Thiếu GitHub Secret WORKER_URL.")

    if not SYNC_SECRET:
        raise RuntimeError("Thiếu GitHub Secret SYNC_SECRET.")

    endpoint = f"{WORKER_URL}/sync/classes"

    payload = {
        "baseline": BASELINE,
        "classes": classes
    }

    headers = {
        "Content-Type": "application/json",
        "X-Sync-Secret": SYNC_SECRET
    }

    print("\nĐang gửi dữ liệu lên Cloudflare Worker...")

    response = requests.post(
        endpoint,
        json=payload,
        headers=headers,
        timeout=90
    )

    print("HTTP status:", response.status_code)

    try:
        result = response.json()
    except ValueError:
        raise RuntimeError(
            "Worker không trả về JSON: " + response.text[:500]
        )

    print("\nKẾT QUẢ ĐỒNG BỘ:")
    print(result)

    response.raise_for_status()

    if result.get("status") != "success":
        raise RuntimeError(
            "Worker báo lỗi: " + str(result)
        )


# =====================================================
# 7. CHƯƠNG TRÌNH CHÍNH
# =====================================================

def main():
    print("========================================")
    print("       DTU COMMUNITY MONITOR")
    print("========================================")

    print("Chế độ khởi tạo dữ liệu:", BASELINE)

    classes = scrape_all_classes()

    print("\nTổng số lớp lấy được:", len(classes))

    send_to_worker(classes)

    print("\nHoàn tất đồng bộ dữ liệu!")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("\nLỖI:", error)
        sys.exit(1)
