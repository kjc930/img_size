"""TB_INSP_IMAGES 를 테스트용 테이블로 복사."""
import argparse
import re

import pyodbc

from img_db_resize import SERVER2, SERVER2_DATABASE, get_connection_string, set_database, set_server

SOURCE_TABLE = "TB_INSP_IMAGES"
TEST_TABLE = "TB_INSP_IMAGES_TEST"


def validate_table_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise SystemExit(f"잘못된 테이블명: {name}")
    return name


def table_exists(cur, table_name: str) -> bool:
    cur.execute(
        "SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = 'dbo' AND TABLE_NAME = ?",
        (table_name,),
    )
    return cur.fetchone() is not None


def copy_rows(source: str, target: str, image_ids: list[str], force: bool, append: bool) -> None:
    source = validate_table_name(source)
    target = validate_table_name(target)

    conn = pyodbc.connect(get_connection_string())
    conn.autocommit = True
    cur = conn.cursor()

    if append:
        if not table_exists(cur, target):
            raise SystemExit(f"{target} 테이블이 없습니다. 먼저 --sample-id 로 생성하세요.")
        for image_id in image_ids:
            cur.execute(f"SET IDENTITY_INSERT dbo.[{target}] ON")
            cur.execute(
                f"""
                INSERT INTO dbo.[{target}]
                SELECT s.*
                FROM dbo.[{source}] s
                WHERE s.IMAGE_ID = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM dbo.[{target}] t WHERE t.IMAGE_ID = s.IMAGE_ID
                  )
                """,
                (image_id,),
            )
            cur.execute(f"SET IDENTITY_INSERT dbo.[{target}] OFF")
            print(f"추가: {image_id}")
    else:
        if table_exists(cur, target):
            if not force:
                raise SystemExit(
                    f"{target} 테이블이 이미 있습니다.\n"
                    f"삭제 후 재복사: --force / 기존에 추가: --append"
                )
            print(f"기존 {target} 삭제...")
            cur.execute(f"DROP TABLE dbo.[{target}]")

        if image_ids:
            placeholders = ",".join("?" for _ in image_ids)
            print(f"{source} → {target} ({len(image_ids)}건: {', '.join(image_ids)})")
            cur.execute(
                f"SELECT * INTO dbo.[{target}] FROM dbo.[{source}] WHERE IMAGE_ID IN ({placeholders})",
                image_ids,
            )
        else:
            print(f"{source} → {target} (전체 복사, 잠시 걸릴 수 있음)...")
            cur.execute(f"SELECT * INTO dbo.[{target}] FROM dbo.[{source}]")

    cur.execute(f"SELECT COUNT(*) FROM dbo.[{target}]")
    test_rows = cur.fetchone()[0]
    cur.execute(
        f"""
        SELECT CAST(SUM(DATALENGTH(IMAGE_FILE)) / 1024.0 / 1024.0 AS DECIMAL(10, 2))
        FROM dbo.[{target}]
        """
    )
    test_mb = cur.fetchone()[0]

    cur.execute(f"SELECT COUNT(*) FROM dbo.[{source}]")
    source_rows = cur.fetchone()[0]

    print("=== 복사 완료 ===")
    print(f"원본 {source}: {source_rows:,}건")
    print(f"테스트 {target}: {test_rows:,}건")
    print(f"테스트 IMAGE_FILE 합: {test_mb or 0} MB")
    print(f"\n리사이즈 테스트: python img_db_resize.py --table {target}")

    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="TB_INSP_IMAGES 테스트 테이블 복사")
    parser.add_argument("--source", default=SOURCE_TABLE, help="원본 테이블")
    parser.add_argument("--target", default=TEST_TABLE, help="복사 대상 테이블")
    parser.add_argument(
        "--sample-id",
        action="append",
        dest="sample_ids",
        help="복사할 IMAGE_ID (여러 번 지정 가능)",
    )
    parser.add_argument("--force", action="store_true", help="기존 테스트 테이블 삭제 후 재복사")
    parser.add_argument("--append", action="store_true", help="기존 테스트 테이블에 행 추가")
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
    args = parser.parse_args()
    set_server(args.server)
    set_database(args.database)
    if args.server:
        print(f"서버: {args.server}")
    if args.database:
        print(f"DB: {args.database}")
    copy_rows(args.source, args.target, args.sample_ids or [], args.force, args.append)


if __name__ == "__main__":
    main()
