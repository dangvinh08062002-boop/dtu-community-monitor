import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://courses.duytan.edu.vn/Modules/academicprogram/CourseClassResult.aspx"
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
    params = {
        "courseid": COURSE_ID,
        "semesterid": SEMESTER_ID,
        "timespan": TIMESPAN,
        "t": str(int(time.time() * 1000)),
    }
    response = session.get(BASE_URL, params=params, timeout=(12, 35))
    if not response.ok:
        raise RuntimeError(f"DTU trả về HTTP {response.status_code} khi truy vấn từ GitHub Actions.")

    html = response.text or ""
    if len(html) < 100 or re.search(r"access denied|request rejected|captcha|cloudflare|forbidden", html[:15000], re.I):
        raise RuntimeError("DTU không trả về trang danh sách lớp hợp lệ (có thể đang chặn hoặc yêu cầu xác thực).")

    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("tr.lop")
    if not rows and not soup.select_one("table"):
        title = clean_cell(soup.title) if soup.title else "không có tiêu đề"
        raise RuntimeError(f"Không nhận diện được bảng lớp DTU (tiêu đề trang: {title[:100]}).")

    result = []
    seen = set()
    teachers = set()
    teacher_filter = re.sub(r"\s+", " ", TEACHER_NAME).casefold()
    for row in rows:
        cells = row.find_all("td", recursive=False)
        minimum_cells = 10 if LOOKUP_TYPE == "teacher_list" else 12
        if len(cells) < minimum_cells:
            continue
        class_code = clean_cell(cells[1])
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
