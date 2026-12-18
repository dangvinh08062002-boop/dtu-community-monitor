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


def clean_cell(cell):
    if cell is None:
        return ""
    for br in cell.find_all("br"):
        br.replace_with(" ")
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()


def parse_seats(raw, class_code):
    text = (raw or "").strip()
    if re.search(r"hết chỗ|het cho|full|đã đủ|da du", text, re.I):
        return 0
    match = re.search(r"\d+", text)
    if not match:
        raise RuntimeError(f"Không đọc được số chỗ của lớp {class_code}: {text or 'ô số chỗ trống'}")
    return int(match.group(0))


def scrape():
    # DTU course IDs and timespan values are numeric. Reject corrupted D1/workflow
    # values instead of silently sending a malformed query string to DTU.
    if not re.fullmatch(r"\d+", str(COURSE_ID).strip()):
        raise RuntimeError(f"course_id không hợp lệ trong danh mục: {COURSE_ID!r}; cần đồng bộ lại course_catalog.")
    if not re.fullmatch(r"\d+", str(SEMESTER_ID).strip()):
        raise RuntimeError(f"semester_id không hợp lệ: {SEMESTER_ID!r}.")
    if not re.fullmatch(r"\d+", str(TIMESPAN).strip()):
        raise RuntimeError(f"timespan không hợp lệ trong danh mục: {TIMESPAN!r}; cần đồng bộ lại course_catalog.")
    # Use the same course-detail route opened by the user's browser:
    # /Sites/Home_ChuongTrinhDaoTao.aspx?p=home_listcoursedetail&courseid=...&timespan=...&t=s
    params = {
        "p": "home_listcoursedetail",
        "courseid": str(COURSE_ID).strip(),
        "timespan": str(TIMESPAN).strip(),
        "t": "s",
    }
    from requests import Request
    prepared_url = session.prepare_request(Request("GET", BASE_URL, params=params)).url
    print(f"DTU request URL: {prepared_url}")
    response = session.get(BASE_URL, params=params, timeout=(15, 45))
    if not response.ok:
        raise RuntimeError(f"DTU trả về HTTP {response.status_code} khi truy vấn từ GitHub Actions.")

    html = response.text or ""
    if len(html) < 100 or re.search(r"access denied|request rejected|captcha|cloudflare|forbidden", html[:15000], re.I):
        raise RuntimeError("DTU không trả về trang danh sách lớp hợp lệ (có thể đang chặn hoặc yêu cầu xác thực).")

    soup = BeautifulSoup(html, "html.parser")
    # DTU's course-detail page may use a different row class from the old
    # CourseClassResult.aspx endpoint. Prefer tr.lop, then identify data rows
    # by a classid link and a 10+ column layout.
    rows = soup.select("tr.lop")
    if not rows:
        rows = []
        for candidate in soup.select("tr"):
            candidate_cells = candidate.find_all("td", recursive=False)
            has_class_link = any("classid" in (a.get("href") or "").lower()
                                 for a in candidate.find_all("a", href=True))
            if len(candidate_cells) >= 10 and has_class_link:
                rows.append(candidate)
    if not rows:
        title = clean_cell(soup.title) if soup.title else "không có tiêu đề"
        table_count = len(soup.select("table"))
        raise RuntimeError(
            f"Không tìm thấy dòng lớp trên trang chi tiết DTU "
            f"(tiêu đề: {title[:100]}, số bảng: {table_count}). "
            "Trang có thể đã đổi cấu trúc hoặc không trả dữ liệu lớp."
        )

    result = []
    seen = set()
    teachers = set()
    teacher_filter = re.sub(r"\s+", " ", TEACHER_NAME).casefold()
    for row in rows:
        cells = row.find_all("td", recursive=False)
        minimum_cells = 10 if LOOKUP_TYPE == "teacher_list" else 12
        if len(cells) < minimum_cells:
            continue
        # Course-detail table order: class code, registration code, type,
        # remaining seats, deadline, weeks, schedule, room, location, teacher.
        class_code = clean_cell(cells[0])
        if not class_code or class_code in seen:
            continue
        seen.add(class_code)
        teacher = clean_cell(cells[9])
        if teacher:
            teachers.add(re.sub(r"\s+", " ", teacher).strip())
        if LOOKUP_TYPE == "teacher_list":
            continue
        if teacher_filter and re.sub(r"\s+", " ", teacher).casefold() != teacher_filter:
            continue
        result.append({
            "class_code": class_code,
            "teacher_name": teacher or "Chưa rõ giảng viên",
            "available_seats": parse_seats(clean_cell(cells[3]), class_code),
            "schedule": clean_cell(cells[6]) or "Chưa có lịch",
            "room": clean_cell(cells[7]) or "Chưa có phòng",
            "location": clean_cell(cells[8]) or "Chưa rõ địa điểm",
        })
    if LOOKUP_TYPE == "teacher_list":
        if not teachers:
            raise RuntimeError(
                f"DTU có trả trang nhưng không trích xuất được giảng viên: "
                f"{len(rows)} dòng lớp, {len(seen)} mã lớp hợp lệ. "
                "Cần kiểm tra cấu trúc tr.lop và cột giảng viên (td thứ 10)."
            )
        return sorted(teachers, key=str.casefold)
    return result


def callback(payload):
    route = "/teacher-list/result" if LOOKUP_TYPE == "teacher_list" else "/lookup/result"
    url = f"{WORKER_URL}{route}"
    response = session.post(
        url,
        json={"lookup_id": LOOKUP_ID, **payload},
        headers={"X-Sync-Secret": SYNC_SECRET, "Content-Type": "application/json"},
        timeout=(10, 45),
    )
    if not response.ok:
        raise RuntimeError(f"Worker callback lỗi HTTP {response.status_code}: {response.text[:400]}")
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Worker callback không trả JSON: {response.text[:300]}")
    if data.get("status") != "success":
        raise RuntimeError(f"Worker không xác nhận callback: {data}")
    print("Đã gửi kết quả tra cứu về Telegram qua Worker.")


def main():
    print(f"Tra cứu trực tiếp {COURSE_CODE}, semester={SEMESTER_ID}, courseid={COURSE_ID}, timespan={TIMESPAN}")
    try:
        result = scrape()
        if LOOKUP_TYPE == "teacher_list":
            callback({"teachers": result, "fetched_at": datetime.now(timezone.utc).isoformat()})
            print(f"Hoàn tất: lấy được {len(result)} giảng viên.")
        else:
            callback({"rows": result, "fetched_at": datetime.now(timezone.utc).isoformat()})
            print(f"Hoàn tất: {len(result)} lớp phù hợp.")
    except Exception as exc:
        message = str(exc)[:650]
        print(f"TRA CỨU THẤT BẠI: {message}")
        try:
            callback({"error": message})
        except Exception as callback_error:
            print(f"KHÔNG THỂ GỬI LỖI VỀ TELEGRAM: {callback_error}")
            raise
        raise


if __name__ == "__main__":
    main()
