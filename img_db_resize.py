import argparse
import io
import os
import re
from datetime import datetime
from pathlib import Path

import pyodbc
from PIL import Image

TARGET_WIDTH = 1024
JPEG_QUALITY = 85

SAMPLE_IMAGE_ID = "20260606171451"
SAMPLE_PART_ID = "1111"
SAMPLE_FILE_NAME = "tmp6F74_IMG_0004.JPG"

OUTPUT_DIR = Path(__file__).resolve().parent / "sample_output"
CONFIG_PATH = Path(__file__).resolve().parent / "config.md"
DEFAULT_DATABASE = "DABOM50_DI"
DEFAULT_TABLE = "TB_INSP_IMAGES_TEST"
SOURCE_TABLE = "TB_INSP_IMAGES"
PROTECTED_TABLES = {SOURCE_TABLE}
SERVER2 = "112.166.127.179,9767"
SERVER2_DATABASE = "DABOM50_AG"
SERVER_DATABASES = {
    "220.123.38.163,9767": "DABOM50_DI",
    SERVER2: SERVER2_DATABASE,
}
_active_server: str | None = None
_active_database: str | None = None


def set_server(server: str | None) -> None:
    global _active_server
    _active_server = server


def set_database(database: str | None) -> None:
    global _active_database
    _active_database = database


def get_active_server() -> str | None:
    return _active_server


def get_active_database() -> str | None:
    return _active_database


def resolve_database(server: str, file_cfg: dict[str, str]) -> str:
    if _active_database:
        return _active_database
    if env_db := os.environ.get("MSSQL_DATABASE"):
        return env_db
    if server == SERVER2 and file_cfg.get("database2"):
        return file_cfg["database2"]
    if file_cfg.get("database"):
        return file_cfg["database"]
    return SERVER_DATABASES.get(server, DEFAULT_DATABASE)


def load_config_from_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip().lower()] = value.strip()
    return values


def get_connection_string(server: str | None = None) -> str:
    if conn_str := os.environ.get("MSSQL_CONNECTION_STRING"):
        return conn_str

    file_cfg = load_config_from_file(CONFIG_PATH)
    server = (
        server
        or _active_server
        or os.environ.get("MSSQL_SERVER")
        or file_cfg.get("서버정보")
        or file_cfg.get("server")
    )
    database = resolve_database(server, file_cfg)
    user = os.environ.get("MSSQL_USER") or file_cfg.get("login")
    password = os.environ.get("MSSQL_PASSWORD") or file_cfg.get("password")
    trusted = os.environ.get("MSSQL_TRUSTED_CONNECTION", "").lower() in ("1", "true", "yes")

    if not server:
        raise SystemExit(
            "DB 연결 정보가 필요합니다.\n"
            f"{CONFIG_PATH.name} 또는 환경변수(MSSQL_SERVER, MSSQL_USER, MSSQL_PASSWORD)를 설정하세요."
        )

    if trusted:
        return (
            f"DRIVER={{ODBC Driver 17 for SQL Server}};"
            f"SERVER={server};DATABASE={database};Trusted_Connection=yes;"
        )

    if not user or password is None:
        raise SystemExit("login/password 정보가 없습니다. config.md 또는 환경변수를 확인하세요.")

    return (
        f"DRIVER={{ODBC Driver 17 for SQL Server}};"
        f"SERVER={server};DATABASE={database};UID={user};PWD={password};"
        "TrustServerCertificate=yes;"
    )


def resize_blob(
    blob: bytes,
    target_width: int,
    jpeg_quality: int,
    skip_below_kb: int = 0,
) -> tuple[bytes | None, tuple[int, int], tuple[int, int] | None, str]:
    """이미지 처리. 반환: (new_blob|None, 원본px, 결과px|None, action)."""
    original_bytes = len(blob)
    if skip_below_kb > 0 and original_bytes <= skip_below_kb * 1024:
        with Image.open(io.BytesIO(blob)) as img:
            return None, img.size, None, "skip_small"

    with Image.open(io.BytesIO(blob)) as img:
        original_size = img.size
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")

        width, height = img.size
        resized = False
        if width > target_width:
            new_height = int(height * target_width / width)
            img = img.resize((target_width, new_height), Image.Resampling.LANCZOS)
            resized = True

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        new_blob = buf.getvalue()

        if len(new_blob) >= original_bytes:
            if resized:
                return new_blob, original_size, img.size, "resized_no_gain"
            return None, original_size, img.size, "skip_no_gain"

        action = "resized" if resized else "recompressed"
        return new_blob, original_size, img.size, action


def validate_table_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise SystemExit(f"잘못된 테이블명: {name}")
    return name


def ensure_safe_table(table: str, apply: bool, allow_source: bool) -> str:
    table = validate_table_name(table)
    if apply and table in PROTECTED_TABLES and not allow_source:
        raise SystemExit(
            f"원본 테이블 '{table}' 은 --apply 로 변경할 수 없습니다.\n"
            f"테스트 테이블 사용: --table {DEFAULT_TABLE}\n"
            f"정말 원본 변경이 필요할 때만: --allow-source-table (주의)"
        )
    return table


def fetch_sample_row(
    cur,
    table: str,
    image_id: str,
    part_id: str | None = None,
    file_name: str | None = None,
):
    table = validate_table_name(table)
    query = f"""
        SELECT
            IMAGE_ID,
            REF_PART_ID,
            IMAGE_FILE_NAME,
            IMAGE_FILE,
            DATALENGTH(IMAGE_FILE) AS image_bytes
        FROM dbo.[{table}]
        WHERE IMAGE_ID = ?
    """
    params: list[str] = [image_id]
    if part_id:
        query += " AND REF_PART_ID = ?"
        params.append(part_id)
    if file_name:
        query += " AND IMAGE_FILE_NAME = ?"
        params.append(file_name)

    cur.execute(query, params)
    row = cur.fetchone()
    if not row:
        raise SystemExit(
            f"대상 행을 찾지 못했습니다.\n"
            f"IMAGE_ID={image_id}, REF_PART_ID={part_id}, IMAGE_FILE_NAME={file_name}"
        )
    return row


def format_kb(num_bytes: int) -> str:
    return f"{num_bytes / 1024:.1f} KB"


def format_mb(num_bytes: int | float) -> str:
    return f"{num_bytes / 1024 / 1024:.2f} MB"


def get_image_file_stats(cur, table: str) -> dict:
    table = validate_table_name(table)
    cur.execute(
        f"""
        SELECT
            COUNT(*) AS total_rows,
            SUM(CASE WHEN IMAGE_FILE IS NOT NULL THEN 1 ELSE 0 END) AS image_rows,
            SUM(DATALENGTH(IMAGE_FILE)) AS image_bytes
        FROM dbo.[{table}]
        """
    )
    total_rows, image_rows, image_bytes = cur.fetchone()
    return {
        "total_rows": total_rows or 0,
        "image_rows": image_rows or 0,
        "image_bytes": image_bytes or 0,
    }


def print_batch_report(
    table: str,
    apply: bool,
    before_bytes: int,
    after_bytes: int,
    image_rows: int,
    counts: dict[str, int],
    file_path: Path | None = None,
) -> None:
    saved = before_bytes - after_bytes
    saved_pct = (saved / before_bytes * 100) if before_bytes else 0

    lines = [
        "=" * 50,
        "=== 일괄 리사이즈 결과 ===",
        f"테이블     : {table}",
        f"모드       : {'APPLY (DB 반영)' if apply else 'DRY-RUN (DB 미변경)'}",
        f"실행 시각  : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "[IMAGE_FILE 용량]",
        f"  변경 전  : {format_mb(before_bytes)} ({image_rows:,}건)",
        f"  변경 후  : {format_mb(after_bytes)}",
        f"  절감     : {format_mb(saved)} ({saved_pct:.1f}%)",
        "",
        "[처리 건수]",
        f"  리사이즈 + 재압축 : {counts['resized']:,}",
        f"  재압축만          : {counts['recompressed']:,}",
        f"  SKIP (KB 이하)    : {counts['skip_small']:,}",
        f"  SKIP (절감 없음)  : {counts['skip_no_gain']:,}",
        f"  UPDATE 실행       : {counts['updated']:,}",
        f"  IMAGE_FILE NULL   : {counts['null_image']:,}",
        f"  오류              : {counts['error']:,}",
        "=" * 50,
    ]
    text = "\n".join(lines)
    print("\n" + text)

    if file_path:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text + "\n", encoding="utf-8")
        print(f"\n리포트 저장: {file_path}")


def run_batch(
    apply: bool,
    table: str,
    allow_source: bool,
    target_width: int,
    jpeg_quality: int,
    skip_below_kb: int,
    limit: int | None,
) -> None:
    table = ensure_safe_table(table, apply, allow_source)
    conn = pyodbc.connect(get_connection_string())
    cur = conn.cursor()

    stats = get_image_file_stats(cur, table)
    before_bytes = stats["image_bytes"]
    image_rows = stats["image_rows"]

    print("=== 일괄 리사이즈 시작 ===")
    if get_active_server():
        print(f"서버       : {get_active_server()}")
    if get_active_database() or get_active_server():
        print(f"DB         : {resolve_database(get_active_server() or '', load_config_from_file(CONFIG_PATH))}")
    print(f"테이블     : {table}")
    print(f"대상       : IMAGE_FILE {image_rows:,}건")
    print(f"변경 전    : {format_mb(before_bytes)}")
    print(f"설정       : width<={target_width}, quality={jpeg_quality}, skip_below={skip_below_kb}KB")
    print(f"모드       : {'APPLY' if apply else 'DRY-RUN'}")
    if limit:
        print(f"제한       : {limit:,}건")
    print()

    query = f"""
        SELECT IMAGE_ID, IMAGE_FILE, DATALENGTH(IMAGE_FILE) AS image_bytes
        FROM dbo.[{table}]
        WHERE IMAGE_FILE IS NOT NULL
        ORDER BY IMAGE_ID
    """
    if limit:
        query += f" OFFSET 0 ROWS FETCH NEXT {limit} ROWS ONLY"
    cur.execute(query)

    counts = {
        "resized": 0,
        "recompressed": 0,
        "skip_small": 0,
        "skip_no_gain": 0,
        "updated": 0,
        "null_image": stats["total_rows"] - image_rows,
        "error": 0,
    }
    after_bytes = before_bytes if not limit else 0
    processed_before = 0
    processed_after = 0
    pending = 0

    rows = cur.fetchall()
    if limit:
        before_bytes = sum(r[2] or 0 for r in rows)
        after_bytes = 0

    for idx, (image_id, blob, row_bytes) in enumerate(rows, start=1):
        row_bytes = row_bytes or len(blob)
        try:
            new_blob, _, _, action = resize_blob(blob, target_width, jpeg_quality, skip_below_kb)
            if action == "resized_no_gain":
                counts["skip_no_gain"] += 1
            elif action in counts:
                counts[action] += 1

            if new_blob is not None and len(new_blob) < len(blob):
                final_bytes = len(new_blob)
                if apply:
                    cur.execute(
                        f"""
                        UPDATE dbo.[{table}]
                        SET IMAGE_FILE = ?, SAVE_DTTM = GETDATE()
                        WHERE IMAGE_ID = ?
                        """,
                        (new_blob, image_id),
                    )
                    pending += 1
                    counts["updated"] += 1
                    if pending >= 50:
                        conn.commit()
                        pending = 0
            else:
                final_bytes = row_bytes

            processed_before += row_bytes
            processed_after += final_bytes

        except Exception as exc:
            counts["error"] += 1
            processed_before += row_bytes
            processed_after += row_bytes
            print(f"[오류] {image_id}: {exc}")

        if idx % 100 == 0 or idx == len(rows):
            pct = idx / len(rows) * 100
            print(f"  진행 {idx:,}/{len(rows):,} ({pct:.1f}%)")

    if apply and pending:
        conn.commit()

    if limit:
        after_bytes = processed_after
        report_before = before_bytes
    else:
        report_before = before_bytes
        if apply:
            after_stats = get_image_file_stats(cur, table)
            after_bytes = after_stats["image_bytes"]
        else:
            after_bytes = processed_after

    report_path = OUTPUT_DIR / f"batch_report_{'apply' if apply else 'dryrun'}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    print_batch_report(table, apply, report_before, after_bytes, len(rows), counts, report_path)

    if not apply:
        print("\nDB 반영: python img_db_resize.py --batch --apply")

    conn.close()


def run_sample(
    apply: bool,
    table: str,
    allow_source: bool,
    image_id: str,
    part_id: str | None,
    file_name: str | None,
    target_width: int,
    jpeg_quality: int,
    skip_below_kb: int,
) -> None:
    table = ensure_safe_table(table, apply, allow_source)
    conn = pyodbc.connect(get_connection_string())
    cur = conn.cursor()

    image_id, part_id, file_name, blob, original_bytes = fetch_sample_row(
        cur, table, image_id, part_id, file_name
    )

    if blob is None:
        raise SystemExit("IMAGE_FILE 이 NULL 입니다.")

    new_blob, before_px, after_px, action = resize_blob(
        blob, target_width, jpeg_quality, skip_below_kb
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    before_path = OUTPUT_DIR / f"{image_id}_before.jpg"
    before_path.write_bytes(blob)

    print("=== 샘플 테스트 ===")
    print(f"테이블         : {table}")
    print(f"IMAGE_ID       : {image_id}")
    print(f"품목코드       : {part_id}")
    print(f"이미지파일명   : {file_name}")
    print(f"원본           : {format_kb(len(blob))} ({before_px[0]}x{before_px[1]})")

    if action == "skip_small":
        print(f"처리           : SKIP (이미 {skip_below_kb}KB 이하)")
        print(f"저장 파일      : {before_path}")
        print("\nDRY-RUN: 원본 유지 (작은 파일은 건드리지 않음)")
        conn.close()
        return

    if action == "skip_no_gain":
        print(f"변환 시도      : {format_kb(len(blob))} ({before_px[0]}x{before_px[1]}) - 해상도 유지")
        print(f"처리           : SKIP (재압축해도 용량 절감 없음)")
        print(f"저장 파일      : {before_path}")
        print("\nDRY-RUN: 원본 유지")
        conn.close()
        return

    after_path = OUTPUT_DIR / f"{image_id}_after.jpg"
    after_path.write_bytes(new_blob)
    saved_bytes = len(blob) - len(new_blob)
    saved_pct = saved_bytes / len(blob) * 100

    action_label = {
        "resized": "리사이즈 + 재압축",
        "recompressed": "재압축만 (해상도 유지)",
        "resized_no_gain": "리사이즈 (용량은 동일/증가)",
    }[action]

    print(f"변환           : {format_kb(len(new_blob))} ({after_px[0]}x{after_px[1]})")
    print(f"처리           : {action_label}")
    print(f"절감           : {format_kb(saved_bytes)} ({saved_pct:.1f}%)")
    print(f"저장 파일      : {before_path}")
    print(f"              : {after_path}")

    if apply:
        if new_blob is None or len(new_blob) >= len(blob):
            print("\nDB UPDATE 생략: 원본 유지")
        else:
            cur.execute(
                f"""
                UPDATE dbo.[{table}]
                SET IMAGE_FILE = ?, SAVE_DTTM = GETDATE()
                WHERE IMAGE_ID = ?
                """,
                (new_blob, image_id),
            )
            conn.commit()
            print(f"\nDB UPDATE 완료: {table}.IMAGE_FILE 갱신됨")
    else:
        print("\nDRY-RUN 모드: DB는 변경하지 않았습니다.")
        print("화면 확인 후 DB 반영: python img_db_resize.py --apply")

    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="TB_INSP_IMAGES IMAGE_FILE 리사이즈")
    parser.add_argument(
        "--table",
        default=DEFAULT_TABLE,
        help=f"대상 테이블 (기본: {DEFAULT_TABLE})",
    )
    parser.add_argument("--batch", action="store_true", help="테이블 전체 IMAGE_FILE 일괄 처리")
    parser.add_argument("--image-id", default=SAMPLE_IMAGE_ID, help="단건 테스트 IMAGE_ID")
    parser.add_argument("--part-id", default=None, help="품목코드 (선택)")
    parser.add_argument("--file-name", default=None, help="이미지파일명 (선택)")
    parser.add_argument("--apply", action="store_true", help="DB IMAGE_FILE UPDATE 실행")
    parser.add_argument("--width", type=int, default=TARGET_WIDTH, help="최대 가로 픽셀 (이보다 작으면 확대 안 함)")
    parser.add_argument("--quality", type=int, default=JPEG_QUALITY, help="JPEG quality (1-95)")
    parser.add_argument(
        "--skip-below-kb",
        type=int,
        default=100,
        help="이 KB 이하는 처리 생략 (0=항상 처리). 기본 100KB",
    )
    parser.add_argument(
        "--allow-source-table",
        action="store_true",
        help=f"원본 {SOURCE_TABLE} 변경 허용 (기본: 차단)",
    )
    parser.add_argument(
        "--server",
        default=None,
        help=f"DB 서버 host,port (기본: config.md). 2번: {SERVER2}",
    )
    parser.add_argument(
        "--database",
        default=None,
        help=f"DB명 (2번 서버 기본: {SERVER2_DATABASE})",
    )
    parser.add_argument("--limit", type=int, default=None, help="일괄 처리 시 최대 건수 (테스트용)")
    args = parser.parse_args()
    set_server(args.server)
    set_database(args.database)

    if args.batch:
        run_batch(
            apply=args.apply,
            table=args.table,
            allow_source=args.allow_source_table,
            target_width=args.width,
            jpeg_quality=args.quality,
            skip_below_kb=args.skip_below_kb,
            limit=args.limit,
        )
        return

    run_sample(
        apply=args.apply,
        table=args.table,
        allow_source=args.allow_source_table,
        image_id=args.image_id,
        part_id=args.part_id,
        file_name=args.file_name,
        target_width=args.width,
        jpeg_quality=args.quality,
        skip_below_kb=args.skip_below_kb,
    )


if __name__ == "__main__":
    main()
