# =====================================================================
#  fill_student_sections.py  -  RUN ONCE (local, then cloud)
#  Gives every OLD student rows in student_sections, from their old
#  users.section (e.g. "Conventional, Islamiyya") and users.class.
#  Students that already have rows are not touched.
#  Usage (from the project folder):  python fill_student_sections.py
# =====================================================================
from database import get_connection

TSARIN = ['Conventional', 'Islamiyya', 'Tahfeez']


def fill(conn):
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT id, section, class FROM users WHERE role = 'student' AND id NOT IN "
                   "(SELECT DISTINCT student_id FROM student_sections)")
    dalibai = cursor.fetchall()
    an_cika = 0
    for d in dalibai:
        for s in (d['section'] or '').split(','):
            s = s.strip()
            if s in TSARIN and d['class']:
                cursor.execute("INSERT INTO student_sections (student_id, section, class) VALUES (%s, %s, %s)",
                               (d['id'], s, d['class']))
                an_cika += 1
    conn.commit()
    return len(dalibai), an_cika


if __name__ == '__main__':
    conn = get_connection()
    try:
        students, rows = fill(conn)
        print(f'Students fixed: {students}. Section rows added: {rows}.')
    finally:
        conn.close()
