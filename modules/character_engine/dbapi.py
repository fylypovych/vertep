"""Small DB-API transaction seam for both packaged pg8000 and test drivers."""
from contextlib import contextmanager


@contextmanager
def transaction(connect):
    conn = connect()
    try:
        if conn.autocommit:
            raise ValueError("transactional database connection required")
        cursor = conn.cursor()
        try:
            yield cursor
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            cursor.close()
    finally:
        conn.close()
