# ── IMPORTS ──
import re
import hmac
import hashlib
import json
import mysql.connector
import cloudinary
import cloudinary.uploader
from config import CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET
import smtplib
import secrets
from config import BREVO_API_KEY
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from config import MAIL_EMAIL, MAIL_PASSWORD
from datetime import datetime, timedelta
from flask import Flask, render_template, request, redirect, url_for, session
from config import SECRET_KEY, PAYSTACK_SECRET_KEY, PAYSTACK_PUBLIC_KEY, PAYSTACK_SUBACCOUNT, SITE_URL
from database import get_connection
import bcrypt
import requests
import os

# ── APP INITIALIZATION ──
app = Flask(__name__, static_folder='static', static_url_path='/static')

# =====================================================================
#  kalanda_da_fitarwa.py   (Term release calendar + automatic promotion)
#  Hausa names:  kalanda = calendar, fitarwa = release, sakamako = result,
#  ci gaba = promotion, maki = pass mark, tarihi = history.
#
#  PART A : constants and helper functions (paste below  app = Flask(...) )
#  PART B : routes (each one REPLACES the old route with the same name)
#  Also needed: the line  import re  at the top of app.py.
# =====================================================================


# ---------------------------------------------------------------------
#  PART A  -  constants and helpers
# ---------------------------------------------------------------------
TSARIN_AJUJUWA = ['Play Pen 1', 'Play Pen 2', 'Nursery 1', 'Nursery 2', 'Nursery 3',
                  'Basic 1', 'Basic 2', 'Basic 3', 'Basic 4', 'Basic 5']
TSARIN_SASHE = ['Conventional', 'Islamiyya', 'Tahfeez']
MAKI_WUCEWA = 50.0          # pass mark: session average needed to be promoted


def aji_na_gaba(aji):
    """Next class after `aji`. Returns None after Basic 5 (the student graduates)."""
    if aji not in TSARIN_AJUJUWA:
        return None
    lamba = TSARIN_AJUJUWA.index(aji)
    return TSARIN_AJUJUWA[lamba + 1] if lamba + 1 < len(TSARIN_AJUJUWA) else None


def sakamakon_da_aka_saki(cursor, term, sess):
    """True only if the admin released this term+session. A term with no row is NOT released."""
    cursor.execute("SELECT released FROM term_release WHERE term = %s AND session = %s", (term, sess))
    layi = cursor.fetchone()
    return bool(layi and layi['released'])


def saki_sakamako(cursor, term, sess, released):
    """Sets released = 1 (release) or 0 (hold back) for one term+session."""
    yanzu = datetime.now() if released else None
    cursor.execute("SELECT term FROM term_release WHERE term = %s AND session = %s", (term, sess))
    if cursor.fetchone():
        cursor.execute("UPDATE term_release SET released = %s, released_at = %s WHERE term = %s AND session = %s",
                       (1 if released else 0, yanzu, term, sess))
    else:
        cursor.execute("INSERT INTO term_release (term, session, released, released_at) VALUES (%s, %s, %s, %s)",
                       (term, sess, 1 if released else 0, yanzu))


def sabunta_layin_dalibi(cursor, sid):
    """Copies the student's sections into users.class / users.section (for the older pages)."""
    cursor.execute("SELECT section, class FROM student_sections WHERE student_id = %s", (sid,))
    layuka = sorted(cursor.fetchall(),
                    key=lambda l: TSARIN_SASHE.index(l['section']) if l['section'] in TSARIN_SASHE else 99)
    if not layuka:
        cursor.execute("UPDATE users SET status = 'graduated' WHERE id = %s", (sid,))
        return
    cursor.execute("UPDATE users SET class = %s, section = %s, status = 'active' WHERE id = %s",
                   (layuka[0]['class'], ', '.join(l['section'] for l in layuka), sid))


def rubuta_tarihi(cursor, sid, sess, sashe, daga, zuwa, maki, aiki):
    """Writes one line of promotion history."""
    cursor.execute(
        "INSERT INTO promotion_history (student_id, session, section, from_class, to_class, average, action) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (sid, sess, sashe, daga, zuwa, maki, aiki)
    )


def ci_gaba_da_dalibi(cursor, sid, sess, maki, sai_an_wuce, aiki='promoted'):
    """Moves one student. sai_an_wuce=True -> move up (aiki = 'promoted' or 'override'),
    False -> hold. Writes one history line per section."""
    cursor.execute("SELECT id, section, class FROM student_sections WHERE student_id = %s", (sid,))
    layuka = cursor.fetchall()
    for layi in layuka:
        gaba = aji_na_gaba(layi['class'])
        if sai_an_wuce:
            if gaba is None:
                cursor.execute("DELETE FROM student_sections WHERE id = %s", (layi['id'],))
                rubuta_tarihi(cursor, sid, sess, layi['section'], layi['class'], 'GRADUATED', maki, 'graduated')
            else:
                cursor.execute("UPDATE student_sections SET class = %s WHERE id = %s", (gaba, layi['id']))
                rubuta_tarihi(cursor, sid, sess, layi['section'], layi['class'], gaba, maki, aiki)
        else:
            rubuta_tarihi(cursor, sid, sess, layi['section'], layi['class'], layi['class'], maki, 'held')
    sabunta_layin_dalibi(cursor, sid)


def gudanar_da_ci_gaba(cursor, sess):
    """Runs promotion ONCE for a session (called when the 3rd term is released).
    Returns the number of students processed, or -1 if it already ran for this session."""
    cursor.execute("SELECT session FROM promotion_runs WHERE session = %s", (sess,))
    if cursor.fetchone():
        return -1

    cursor.execute("SELECT id FROM users WHERE role = 'student' AND COALESCE(status, 'active') = 'active'")
    dalibai = cursor.fetchall()
    cursor.execute("SELECT student_id, AVG(total_score) AS maki FROM results WHERE session = %s GROUP BY student_id",
                   (sess,))
    maki_na = {r['student_id']: float(r['maki']) for r in cursor.fetchall()}

    an_yi = 0
    for dalibi in dalibai:
        sid = dalibi['id']
        maki = maki_na.get(sid)
        sai_an_wuce = maki is not None and maki >= MAKI_WUCEWA
        cursor.execute("SELECT id FROM student_sections WHERE student_id = %s", (sid,))
        if not cursor.fetchall():
            continue
        ci_gaba_da_dalibi(cursor, sid, sess, maki, sai_an_wuce)
        an_yi += 1

    cursor.execute("INSERT INTO promotion_runs (session, ran_at) VALUES (%s, %s)", (sess, datetime.now()))
    return an_yi


def mayar_da_ci_gaba(cursor, sid, sess):
    """Undo: puts the student back in the class they had before the promotion of this session."""
    cursor.execute(
        "SELECT * FROM promotion_history WHERE student_id = %s AND session = %s "
        "AND action IN ('promoted', 'graduated', 'override')", (sid, sess))
    for layi in cursor.fetchall():
        cursor.execute("SELECT id FROM student_sections WHERE student_id = %s AND section = %s",
                       (sid, layi['section']))
        if cursor.fetchone():
            cursor.execute("UPDATE student_sections SET class = %s WHERE student_id = %s AND section = %s",
                           (layi['from_class'], sid, layi['section']))
        else:
            cursor.execute("INSERT INTO student_sections (student_id, section, class) VALUES (%s, %s, %s)",
                           (sid, layi['section'], layi['from_class']))
        cursor.execute("UPDATE promotion_history SET action = %s WHERE id = %s",
                       ('undone_' + layi['action'], layi['id']))
    sabunta_layin_dalibi(cursor, sid)


def tilasta_ci_gaba(cursor, sid, sess, maki):
    """Admin override: moves a HELD student up one class anyway."""
    cursor.execute("SELECT id FROM student_sections WHERE student_id = %s", (sid,))
    if not cursor.fetchall():
        return
    ci_gaba_da_dalibi(cursor, sid, sess, maki, True, aiki='override')
    cursor.execute(
        "UPDATE promotion_history SET action = 'overridden' WHERE student_id = %s AND session = %s AND action = 'held'",
        (sid, sess))
    cursor.execute("UPDATE users SET status = 'active' WHERE id = %s", (sid,))


# ---------------------------------------------------------------------
#  PART B  -  routes (each one REPLACES the old route with the same name)
# ---------------------------------------------------------------------

# ===== Admin: settings = current term + release calendar + promotion =====
@app.route('/admin/settings', methods=['GET', 'POST'])
def admin_settings():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None
        error = None

        if request.method == 'POST':
            aiki = request.form.get('action', '')
            term = request.form.get('term', '')
            sess = request.form.get('session', '').strip()
            try:
                conn.start_transaction()
                if aiki == 'set_current':
                    if term not in ('1st', '2nd', '3rd') or not re.fullmatch(r'\d{4}/\d{4}', sess):
                        raise ValueError('Choose a term and a session like 2026/2027.')
                    cursor.execute("UPDATE school_info SET current_term = %s, current_session = %s WHERE id = 1",
                                   (term, sess))
                    success = f'Current term is now {term} Term, {sess}.'

                elif aiki in ('release', 'hold'):
                    if term not in ('1st', '2nd', '3rd') or not re.fullmatch(r'\d{4}/\d{4}', sess):
                        raise ValueError('Choose a term and a session like 2026/2027.')
                    saki_sakamako(cursor, term, sess, aiki == 'release')
                    success = f'{term} Term {sess} results are now ' + ('RELEASED to students.' if aiki == 'release' else 'hidden from students.')
                    if aiki == 'release' and term == '3rd':
                        an_yi = gudanar_da_ci_gaba(cursor, sess)
                        if an_yi == -1:
                            success += ' Promotion for this session had already run.'
                        else:
                            success += f' Promotion ran for {an_yi} student(s). Check the Promotion page.'
                conn.commit()
            except ValueError as e:
                conn.rollback()
                error = str(e)
            except Exception:
                conn.rollback()
                app.logger.exception('settings update failed')
                error = 'Could not save. Please try again.'

        cursor.execute("SELECT * FROM school_info WHERE id = 1")
        info = cursor.fetchone()
        cursor.execute("SELECT * FROM term_release ORDER BY session DESC, term")
        releases = cursor.fetchall()
        cursor.execute("SELECT session, ran_at FROM promotion_runs ORDER BY session DESC")
        runs = cursor.fetchall()

        return render_template('admin_settings.html',
            info=info, releases=releases, runs=runs,
            success=success, error=error, active='settings')
    finally:
        conn.close()


# ===== Admin: promotion review (revert / override) =====
@app.route('/admin/promotion', methods=['GET', 'POST'])
def admin_promotion():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        sess = request.values.get('session', '').strip()
        success = None
        error = None

        if request.method == 'POST' and re.fullmatch(r'\d{4}/\d{4}', sess):
            sid = request.form.get('student_id')
            aiki = request.form.get('action', '')
            try:
                conn.start_transaction()
                if aiki == 'revert':
                    mayar_da_ci_gaba(cursor, sid, sess)
                    success = 'Student returned to the previous class.'
                elif aiki == 'override':
                    cursor.execute("SELECT average FROM promotion_history WHERE student_id = %s AND session = %s LIMIT 1",
                                   (sid, sess))
                    maki_layi = cursor.fetchone()
                    tilasta_ci_gaba(cursor, sid, sess, maki_layi['average'] if maki_layi else None)
                    success = 'Student promoted (admin override).'
                conn.commit()
            except Exception:
                conn.rollback()
                app.logger.exception('promotion action failed')
                error = 'Could not complete the action. Please try again.'

        tarihi = []
        if re.fullmatch(r'\d{4}/\d{4}', sess):
            cursor.execute(
                "SELECT h.*, u.full_name, u.admission_number FROM promotion_history h "
                "JOIN users u ON u.id = h.student_id WHERE h.session = %s ORDER BY u.full_name, h.id", (sess,))
            tarihi = cursor.fetchall()

        dalibai = {}
        for layi in tarihi:
            d = dalibai.setdefault(layi['student_id'], {
                'id': layi['student_id'], 'name': layi['full_name'], 'adm': layi['admission_number'],
                'average': layi['average'], 'lines': [], 'can_revert': False, 'can_override': False})
            d['lines'].append(layi)
            if layi['action'] in ('promoted', 'graduated', 'override'):
                d['can_revert'] = True
            if layi['action'] == 'held':
                d['can_override'] = True

        return render_template('admin_promotion.html',
            sess=sess, students=list(dalibai.values()),
            success=success, error=error, active='settings')
    finally:
        conn.close()


# ===== Student: results (only released terms) =====


# ===== Student: report card (only released terms) =====


# ===== Student dashboard: summary of the CURRENT term (only if released) =====
@app.route('/dashboard')
def student_dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
        student = cursor.fetchone()
        cursor.execute("SELECT current_term, current_session FROM school_info WHERE id = 1")
        current = cursor.fetchone()

        saki = sakamakon_da_aka_saki(cursor, current['current_term'], current['current_session'])
        current_results = []
        if saki:
            cursor.execute("SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s",
                           (user_id, current['current_term'], current['current_session']))
            current_results = cursor.fetchall()

        average = round(sum(r['total_score'] for r in current_results) / len(current_results), 1) if current_results else 0
        cursor.execute("SELECT SUM(amount - amount_paid) AS balance FROM fees WHERE student_id = %s AND status != 'paid'",
                       (user_id,))
        total_balance = cursor.fetchone()['balance'] or 0
    finally:
        conn.close()

    return render_template('dashboard.html',
        name=session['full_name'], role=session['role'], student=student,
        current_term=current['current_term'], current_session=current['current_session'],
        subjects_count=len(current_results), average=average, total_balance=total_balance,
        released=saki, active='dashboard', notifications=get_notifications(user_id))


# ── SUBJECT LIST ──
# HOW TO ADD A NEW SUBJECT: write its name in capital letters inside quotes,
# put a comma after it, and add it on the line marked below. Save and push. Done.
JERIN_FANNONI = [
    'AL-QURAN', 'AL-HADEETH', 'AL-TAUHEED', 'AL-FIQHU', 'AL-HURUF', 'AL-ARQAM',
    'NUMERACY', 'LITERACY', 'SOCIAL SCIENCE', 'NURSERY NORMS', 'QADDU',
    # ADD THE 12th SUBJECT ABOVE THIS LINE, for example:  'COMPUTER',
]

@app.context_processor
def ba_da_fannoni():
    return {'fannoni': JERIN_FANNONI}


# ---------------------------------------------------------------------
#  PART A (from sashe_da_aji_code.py) - Sections, Classes & Helpers
# ---------------------------------------------------------------------
JERIN_SASHE = ['Conventional', 'Islamiyya', 'Tahfeez']
JERIN_AJI = ['Play Pen 1', 'Play Pen 2', 'Nursery 1', 'Nursery 2', 'Nursery 3',
             'Basic 1', 'Basic 2', 'Basic 3', 'Basic 4', 'Basic 5']


@app.context_processor
def ba_da_sashe_da_aji():
    # Makes jerin_sashe and jerin_aji available in all Jinja templates
    return {'jerin_sashe': JERIN_SASHE, 'jerin_aji': JERIN_AJI}


def karanta_sashe_da_aji(form):
    """Reads ticked sections and the class chosen for each section."""
    wadanda_aka_zaba = form.getlist('sections')
    jerin = []
    for sashe in JERIN_SASHE:
        if sashe in wadanda_aka_zaba:
            aji = form.get('class_' + sashe, '')
            if aji in JERIN_AJI:
                jerin.append((sashe, aji))
    return jerin


def karanta_sashe_na_dalibi(cursor, dalibi_id):
    """Returns (section, class) rows for a student sorted by JERIN_SASHE."""
    cursor.execute("SELECT section, class FROM student_sections WHERE student_id = %s", (dalibi_id,))
    layuka = cursor.fetchall()
    layuka.sort(key=lambda layi: JERIN_SASHE.index(layi['section']) if layi['section'] in JERIN_SASHE else 99)
    return layuka


def ajiye_sashe_na_dalibi(cursor, dalibi_id, jerin):
    """Saves student_sections rows and syncs legacy users.section and users.class."""
    cursor.execute("DELETE FROM student_sections WHERE student_id = %s", (dalibi_id,))
    for sashe, aji in jerin:
        cursor.execute(
            "INSERT INTO student_sections (student_id, section, class) VALUES (%s, %s, %s)",
            (dalibi_id, sashe, aji)
        )
    cursor.execute(
        "UPDATE users SET section = %s, class = %s WHERE id = %s",
        (', '.join(sashe for sashe, _ in jerin), jerin[0][1], dalibi_id)
    )




def dalibai_na_malami(cursor, malami_id, aji_tace='', sashe_tace=''):
    """Returns student rows visible to a teacher based on assigned_sections."""
    cursor.execute("SELECT assigned_sections FROM teachers WHERE user_id = %s", (malami_id,))
    layi = cursor.fetchone() or {}
    sashen_malami = [s.strip() for s in (layi.get('assigned_sections') or '').split(',') if s.strip()]

    sharudda = ["u.role = 'student'"]
    kimomi = []
    if sashen_malami:
        sharudda.append("ss.section IN (" + ','.join(['%s'] * len(sashen_malami)) + ")")
        kimomi.extend(sashen_malami)
    if aji_tace:
        sharudda.append("ss.class = %s")
        kimomi.append(aji_tace)
    if sashe_tace:
        sharudda.append("ss.section = %s")
        kimomi.append(sashe_tace)

    cursor.execute(
        "SELECT u.id, u.full_name, u.passport, u.email, u.admission_number, "
        "ss.class AS class, ss.section AS section "
        "FROM users u JOIN student_sections ss ON ss.student_id = u.id "
        "WHERE " + " AND ".join(sharudda) + " ORDER BY u.full_name, ss.section",
        tuple(kimomi)
    )
    return cursor.fetchall()


# ── SESSION & CLOUDINARY CONFIG ──
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = timedelta(minutes=30)

cloudinary.config(
    cloud_name=CLOUDINARY_CLOUD_NAME,
    api_key=CLOUDINARY_API_KEY,
    api_secret=CLOUDINARY_API_SECRET,
    secure=True
)

def loda_hoto_zuwa_gajimare(fayil, babban_fayil='assibyaan'):
    sakamako = cloudinary.uploader.upload(
        fayil,
        folder=babban_fayil,
        resource_type='image'
    )
    return sakamako['secure_url']

@app.template_filter('mahadin_hoto')
def mahadin_hoto(sunan_hoto):
    if not sunan_hoto:
        return url_for('static', filename='uploads/default.png')
    if sunan_hoto.startswith('http'):
        return sunan_hoto
    return url_for('static', filename='uploads/' + sunan_hoto)

# Login attempt tracking
login_attempts = {}

# Helper function to get unread notifications
def get_notifications(user_id):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("""
        SELECT n.* FROM notifications n
        WHERE n.id NOT IN (
            SELECT notification_id FROM notification_reads
            WHERE user_id = %s
        )
        ORDER BY n.created_at DESC
    """, (user_id,))
    notifications = cursor.fetchall()
    conn.close()
    return notifications

# Home route
@app.route('/')
def home():
    return redirect(url_for('login'))

# Login route
@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        identifier = request.form['email']
        password = request.form['password']
        ip = request.remote_addr

        if ip in login_attempts:
            attempts, locked_time = login_attempts[ip]
            if attempts >= 5:
                time_diff = (datetime.now() - locked_time).seconds
                if time_diff < 300:
                    mins_left = round((300 - time_diff) / 60)
                    error = f'Too many failed attempts. Try again in {mins_left} minute(s).'
                    return render_template('login.html', error=error)
                else:
                    login_attempts.pop(ip)

        conn = get_connection()
        cursor = conn.cursor(dictionary=True)

        cursor.execute("SELECT * FROM users WHERE admission_number = %s", (identifier,))
        user = cursor.fetchone()
        if not user:
            cursor.execute("SELECT * FROM users WHERE email = %s", (identifier,))
            user = cursor.fetchone()
        conn.close()

        if user and bcrypt.checkpw(password.encode('utf-8'), user['password'].encode('utf-8')):
            if ip in login_attempts:
                login_attempts.pop(ip)
            session.permanent = True
            session['user_id'] = user['id']
            session['full_name'] = user['full_name']
            session['role'] = user['role']
            if user['role'] == 'admin':
                return redirect(url_for('admin_dashboard'))
            elif user['role'] == 'teacher':
                return redirect(url_for('teacher_dashboard'))
            else:
                return redirect(url_for('student_dashboard'))
        else:
            if ip in login_attempts:
                attempts, _ = login_attempts[ip]
                login_attempts[ip] = (attempts + 1, datetime.now())
            else:
                login_attempts[ip] = (1, datetime.now())

            attempts_left = 5 - login_attempts[ip][0]
            if attempts_left > 0:
                error = f'Invalid login details. {attempts_left} attempt(s) remaining.'
            else:
                error = 'Too many failed attempts. Try again in 5 minutes.'

    return render_template('login.html', error=error)






# Fees route


# Bulk Fee Schedule
@app.route('/admin/bulk_fees', methods=['GET', 'POST'])
def admin_bulk_fees():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()
    success = None

    if request.method == 'POST':
        classes = request.form.getlist('classes')
        sections = request.form.getlist('sections')
        fee_type = request.form['fee_type']
        term = request.form['term']
        academic_session = request.form['session']
        amount = float(request.form['amount'])
        due_date = request.form['due_date']

        count = 0
        for cls in classes:
            for sec in sections:
                cursor.execute(
                    """INSERT INTO fee_schedule (class, section, fee_type, term, session, amount, due_date)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE amount = %s, due_date = %s""",
                    (cls, sec, fee_type, term, academic_session, amount, due_date, amount, due_date)
                )
                count += 1
        conn.commit()
        success = f'Applied to {count} class/section combinations!'

    conn.close()
    return render_template('admin_bulk_fees.html', success=success, active='bulk_fees')


# ── PART B REPLACED ROUTE: backfill_fees ──
@app.route('/admin/backfill_fees')
def backfill_fees():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id FROM users WHERE role = 'student'")
        dalibai = cursor.fetchall()

        jimilla = 0
        for dalibi in dalibai:
            jerin = [(layi['section'], layi['class']) for layi in karanta_sashe_na_dalibi(cursor, dalibi['id'])]
            if jerin:
                jimilla += samar_da_kudin_dalibi(cursor, dalibi['id'], jerin)
        conn.commit()
    finally:
        conn.close()

    return (f"<h2 style='font-family:sans-serif; padding:40px;'>Backfill complete! {jimilla} new fee records "
            f"created for existing students.<br><br><a href='/admin'>Back to Admin Dashboard</a></h2>")


# ── PART B REPLACED ROUTE: my_teachers ──
@app.route('/my_teachers')
def my_teachers():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        sashe_na_dalibi = karanta_sashe_na_dalibi(cursor, session['user_id'])

        cursor.execute("""
            SELECT users.full_name, users.email, teachers.phone, teachers.subjects,
                   teachers.qualification, teachers.assigned_classes, teachers.assigned_sections
            FROM teachers
            JOIN users ON teachers.user_id = users.id
        """)
        duk_malamai = cursor.fetchall()
    finally:
        conn.close()

    teachers_list = []
    for malami in duk_malamai:
        ajin_malami = [a.strip() for a in (malami['assigned_classes'] or '').split(',') if a.strip()]
        sashen_malami = [s.strip() for s in (malami['assigned_sections'] or '').split(',') if s.strip()]
        for layi in sashe_na_dalibi:
            aji_ya_dace = layi['class'] in ajin_malami
            sashe_ya_dace = (not sashen_malami) or layi['section'] in sashen_malami
            if aji_ya_dace and sashe_ya_dace:
                teachers_list.append(malami)
                break

    return render_template('my_teachers.html',
        teachers_list=teachers_list,
        student_class=', '.join(f"{layi['section']}: {layi['class']}" for layi in sashe_na_dalibi),
        name=session['full_name'],
        role=session['role'],
        active='my_teachers'
    )


# Payment confirmation page
@app.route('/pay/<int:fee_id>')
def payment(fee_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM fees WHERE id = %s AND student_id = %s", (fee_id, session['user_id']))
    fee = cursor.fetchone()
    cursor.execute("SELECT email FROM users WHERE id = %s", (session['user_id'],))
    user = cursor.fetchone()
    conn.close()

    if not fee:
        return redirect(url_for('fees'))

    balance = float(fee['amount']) - float(fee['amount_paid'])
    commission = 150
    total_charge = balance + commission

    return render_template('payment.html',
        fee=fee,
        balance=balance,
        commission=commission,
        total_charge=total_charge,
        email=user['email'],
        role=session['role'],
        name=session['full_name'],
        active='fees'
    )

# Actually initiate payment with Paystack
@app.route('/pay_confirm/<int:fee_id>')
def pay_confirm(fee_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM fees WHERE id = %s AND student_id = %s", (fee_id, session['user_id']))
    fee = cursor.fetchone()
    cursor.execute("SELECT email FROM users WHERE id = %s", (session['user_id'],))
    user = cursor.fetchone()
    conn.close()

    if not fee:
        return redirect(url_for('fees'))

    balance = float(fee['amount']) - float(fee['amount_paid'])
    commission = 150
    total_charge = balance + commission

    headers = {
        "Authorization": f"Bearer {PAYSTACK_SECRET_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "email": user['email'],
        "amount": int(total_charge * 100),
        "subaccount": PAYSTACK_SUBACCOUNT,
        "transaction_charge": commission * 100,
        "bearer": "subaccount",
        "reference": f"ASI_{fee_id}_{int(datetime.now().timestamp())}",
        "callback_url": f"{SITE_URL.rstrip('/')}/verify_payment",
        "metadata": {
            "fee_id": fee_id,
            "student_id": session['user_id'],
            "balance": balance
        }
    }

    response = requests.post(
        "https://api.paystack.co/transaction/initialize",
        headers=headers,
        json=payload
    )
    data = response.json()

    if data.get('status'):
        return redirect(data['data']['authorization_url'])
    else:
        return f"<h2 style='font-family:sans-serif; padding:40px;'>Payment initialization failed: {data.get('message', 'Unknown error')}<br><br><a href='/fees'>← Back to Fees</a></h2>"

# Verify Payment & Webhook helpers
def sabunta_biyan_kudi(reference):
    kanun_aiki = {'Authorization': f'Bearer {PAYSTACK_SECRET_KEY}'}
    amsa = requests.get(
        f'https://api.paystack.co/transaction/verify/{reference}',
        headers=kanun_aiki, timeout=20
    ).json()

    if not amsa.get('status') or amsa['data']['status'] != 'success':
        return False

    bayanai = amsa['data'].get('metadata') or {}
    fee_id = bayanai.get('fee_id')
    kudin_makaranta = bayanai.get('balance')
    if fee_id is None or kudin_makaranta is None:
        return False
    if amsa['data']['amount'] < int(float(kudin_makaranta) * 100):
        return False

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        conn.start_transaction()
        try:
            cursor.execute(
                "INSERT INTO payments (reference, fee_id, student_id, amount) VALUES (%s, %s, %s, %s)",
                (reference, fee_id, bayanai.get('student_id'), kudin_makaranta)
            )
        except mysql.connector.IntegrityError:
            conn.rollback()
            return True

        cursor.execute("SELECT * FROM fees WHERE id = %s", (fee_id,))
        fee = cursor.fetchone()
        if not fee:
            conn.rollback()
            return False

        sabon_adadi = float(fee['amount_paid']) + float(kudin_makaranta)
        matsayi = 'paid' if sabon_adadi >= float(fee['amount']) else 'partial'
        cursor.execute(
            "UPDATE fees SET amount_paid = %s, status = %s WHERE id = %s",
            (sabon_adadi, matsayi, fee_id)
        )
        conn.commit()
        return True
    finally:
        conn.close()


@app.route('/verify_payment')
def verify_payment():
    reference = request.args.get('reference') or request.args.get('trxref')
    if reference:
        sabunta_biyan_kudi(reference)
    if 'user_id' not in session:
        return redirect(url_for('login'))
    return redirect(url_for('fees'))


@app.route('/paystack_webhook', methods=['POST'])
def paystack_webhook():
    sa_hannu = request.headers.get('x-paystack-signature', '')
    jikin_sako = request.get_data()
    sa_hannu_na_gaskiya = hmac.new(
        PAYSTACK_SECRET_KEY.encode('utf-8'), jikin_sako, hashlib.sha512
    ).hexdigest()
    if not hmac.compare_digest(sa_hannu, sa_hannu_na_gaskiya):
        return 'invalid signature', 401

    lamari = json.loads(jikin_sako)
    if lamari.get('event') == 'charge.success':
        sabunta_biyan_kudi(lamari['data']['reference'])
    return 'ok', 200


# Student Profile
@app.route('/profile', methods=['GET', 'POST'])
def student_profile():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        if 'passport' in request.files:
            file = request.files['passport']
            if file.filename != '':
                passport_filename = loda_hoto_zuwa_gajimare(file)
                cursor.execute("UPDATE users SET passport = %s WHERE id = %s", (passport_filename, session['user_id']))
                conn.commit()
                success = 'Passport photo updated!'

    cursor.execute("SELECT * FROM users WHERE id = %s", (session['user_id'],))
    student = cursor.fetchone()
    conn.close()

    return render_template('student_profile.html',
        student=student,
        role=session['role'],
        name=session['full_name'],
        success=success,
        active='profile'
    )

# CBT route
@app.route('/cbt')
def cbt():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM questions WHERE term = '1st' AND session = '2024/2025'")
    questions = cursor.fetchall()
    cursor.execute("SELECT DISTINCT subject FROM questions WHERE term = '1st' AND session = '2024/2025'")
    subjects = [row['subject'] for row in cursor.fetchall()]
    cursor.execute(
        "SELECT * FROM cbt_results WHERE student_id = %s ORDER BY taken_at DESC",
        (session['user_id'],)
    )
    cbt_results = cursor.fetchall()
    conn.close()

    return render_template('cbt.html',
        questions=questions,
        subjects=subjects,
        cbt_results=cbt_results,
        role=session['role'],
        name=session['full_name'],
        active='cbt'
    )

# Submit CBT route
@app.route('/submit_cbt', methods=['POST'])
def submit_cbt():
    if 'user_id' not in session:
        return {'status': 'error'}, 401

    data = request.get_json()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO cbt_results (student_id, subject, score, total_questions, term, session) VALUES (%s, %s, %s, %s, %s, %s)",
        (session['user_id'], data['subject'], data['score'], data['total'], data['term'], data['session'])
    )
    conn.commit()
    conn.close()
    return {'status': 'success'}

# Blog route
@app.route('/blog')
def blog():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    category = request.args.get('category', None)
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    if category:
        cursor.execute(
            "SELECT * FROM blog_posts WHERE category = %s ORDER BY created_at DESC",
            (category,)
        )
    else:
        cursor.execute("SELECT * FROM blog_posts ORDER BY created_at DESC")

    posts = cursor.fetchall()
    conn.close()

    return render_template('blog.html',
        posts=posts,
        role=session['role'],
        name=session['full_name'],
        active_category=category,
        active='blog'
    )

# About route
@app.route('/about')
def about():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM school_info WHERE id = 1")
    info = cursor.fetchone()
    conn.close()

    return render_template('about.html',
        info=info,
        role=session['role'],
        name=session['full_name'],
        active='about'
    )

# FAQs route
@app.route('/faqs')
def faqs():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    return render_template('faqs.html',
        role=session['role'],
        name=session['full_name'],
        active='faqs'
    )

# Questions route
@app.route('/questions')
def questions():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT DISTINCT subject FROM questions")
    subjects = cursor.fetchall()
    conn.close()

    return render_template('questions.html',
        subjects=subjects,
        role=session['role'],
        name=session['full_name'],
        active='questions'
    )

# Mark notification as read
@app.route('/mark_read/<int:notif_id>')
def mark_read(notif_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO notification_reads (notification_id, user_id) VALUES (%s, %s)",
            (notif_id, session['user_id'])
        )
        conn.commit()
    except:
        pass
    conn.close()
    return redirect(request.referrer or url_for('student_dashboard'))

# ── ADMIN ROUTES ──
@app.route('/admin')
def admin_dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    if session['role'] != 'admin':
        return redirect(url_for('student_dashboard'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT COUNT(*) as count FROM users WHERE role = 'student'")
    total_students = cursor.fetchone()['count']
    cursor.execute("SELECT COUNT(*) as count FROM results")
    total_results = cursor.fetchone()['count']
    cursor.execute("SELECT COUNT(*) as count FROM fees")
    total_fees = cursor.fetchone()['count']
    cursor.execute("SELECT COUNT(*) as count FROM blog_posts")
    total_posts = cursor.fetchone()['count']

    cursor.execute("SELECT SUM(amount - amount_paid) as total_owed FROM fees WHERE status != 'paid'")
    total_owed_row = cursor.fetchone()
    total_owed = total_owed_row['total_owed'] or 0

    conn.close()

    return render_template('admin_dashboard.html',
        total_students=total_students,
        total_results=total_results,
        total_fees=total_fees,
        total_posts=total_posts,
        total_owed=total_owed,
        active='dashboard',
        notifications=get_notifications(session['user_id'])
    )


# ── PART B REPLACED ROUTE: admin_students ──
@app.route('/admin/students', methods=['GET', 'POST'])
def admin_students():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        error = None
        success = None
        tab = request.args.get('tab', 'students')

        if request.method == 'POST':
            member_type = request.form.get('member_type')
            full_name = request.form['full_name']
            password = request.form['password']
            hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())

            if member_type == 'student':
                tab = 'students'
                email = request.form.get('email') or None
                jerin = karanta_sashe_da_aji(request.form)

                if not jerin or len(jerin) != len(request.form.getlist('sections')):
                    error = 'Tick at least one section and choose a class for every ticked section.'
                else:
                    passport_filename = 'default.png'
                    if 'passport' in request.files:
                        fayil = request.files['passport']
                        if fayil.filename != '':
                            passport_filename = loda_hoto_zuwa_gajimare(fayil)

                    conn.start_transaction()
                    try:
                        admission_number = lamba_shiga_ta_gaba(cursor, datetime.now().year)

                        cursor.execute(
                            """INSERT INTO users
                            (full_name, email, password, role, passport, class, section, age,
                             guardian_name, guardian_phone, guardian_email, address, admission_date, admission_number)
                            VALUES (%s,%s,%s,'student',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (full_name, email, hashed.decode('utf-8'), passport_filename,
                             jerin[0][1], ', '.join(sashe for sashe, _ in jerin),
                             request.form.get('age') or None,
                             request.form.get('guardian_name'), request.form.get('guardian_phone'),
                             request.form.get('guardian_email'), request.form.get('address'),
                             request.form.get('admission_date') or None, admission_number)
                        )
                        sabon_dalibi_id = cursor.lastrowid
                        ajiye_sashe_na_dalibi(cursor, sabon_dalibi_id, jerin)
                        samar_da_kudin_dalibi(cursor, sabon_dalibi_id, jerin)
                        conn.commit()
                        success = (f'Student {full_name} enrolled successfully! Admission Number: {admission_number} '
                                   f'- please share this with the guardian, it is their login username.')
                    except Exception:
                        conn.rollback()
                        app.logger.exception('student enrollment failed')
                        error = 'Could not enroll the student. Check that the email is not already used.'

            elif member_type == 'staff':
                tab = 'staff'
                email = request.form['email']
                role = request.form.get('role')
                subjects = fannoni_daga_form(cursor, request.form)
                phone = request.form.get('phone', '')
                assigned_classes = ', '.join(request.form.getlist('assigned_classes'))
                an_zaba = request.form.getlist('assigned_sections')
                assigned_sections = ', '.join(sashe for sashe in JERIN_SASHE if sashe in an_zaba)

                if role == 'teacher' and not assigned_classes:
                    error = 'Give the teacher at least one class and the subjects he teaches in it.'
                else:
                    conn.start_transaction()
                    try:
                        cursor.execute(
                            "INSERT INTO users (full_name, email, password, role) VALUES (%s, %s, %s, %s)",
                            (full_name, email, hashed.decode('utf-8'), role)
                        )
                        sabon_ma_aikaci_id = cursor.lastrowid
                        if role == 'teacher':
                            ajiye_fannonin_malami(cursor, sabon_ma_aikaci_id, request.form)

                        if role == 'teacher':
                            cursor.execute(
                                "INSERT INTO teachers (user_id, phone, subjects, qualification, assigned_classes, assigned_sections) "
                                "VALUES (%s, %s, %s, %s, %s, %s)",
                                (sabon_ma_aikaci_id, phone, subjects, '', assigned_classes, assigned_sections)
                            )
                        if role == 'admin':
                            cursor.execute(
                                "INSERT INTO notifications (title, message, type, created_by) VALUES (%s, %s, %s, %s)",
                                ('New Admin Account Created',
                                 f'{session["full_name"]} added a new admin account: {full_name} ({email}).',
                                 'warning', session['user_id'])
                            )
                        conn.commit()
                        success = f'Staff {full_name} added successfully!'
                    except Exception:
                        conn.rollback()
                        app.logger.exception('staff enrollment failed')
                        error = 'Could not add the staff member. Check that the email is not already used.'

        ajin_da_aka_zaba = request.args.get('aji', '')
        sashen_da_aka_zaba = request.args.get('sashe', '')
        shekarar_da_aka_zaba = request.args.get('shekara', '')

        sharudda = ["role = 'student'"]
        kimomi = []
        sharudda_na_sashe = []
        if ajin_da_aka_zaba:
            sharudda_na_sashe.append("class = %s")
            kimomi.append(ajin_da_aka_zaba)
        if sashen_da_aka_zaba:
            sharudda_na_sashe.append("section = %s")
            kimomi.append(sashen_da_aka_zaba)
        if sharudda_na_sashe:
            sharudda.append("id IN (SELECT student_id FROM student_sections WHERE " + " AND ".join(sharudda_na_sashe) + ")")
        if shekarar_da_aka_zaba:
            sharudda.append("YEAR(admission_date) = %s")
            kimomi.append(shekarar_da_aka_zaba)

        cursor.execute("SELECT * FROM users WHERE " + " AND ".join(sharudda) + " ORDER BY created_at DESC", tuple(kimomi))
        students = cursor.fetchall()

        cursor.execute("SELECT student_id, section, class FROM student_sections")
        sashe_na_dalibi = {}
        for layi in cursor.fetchall():
            sashe_na_dalibi.setdefault(layi['student_id'], []).append(layi)
        for jerin_layuka in sashe_na_dalibi.values():
            jerin_layuka.sort(key=lambda layi: JERIN_SASHE.index(layi['section']) if layi['section'] in JERIN_SASHE else 99)

        cursor.execute("SELECT DISTINCT YEAR(admission_date) AS shekara FROM users WHERE role = 'student' AND admission_date IS NOT NULL ORDER BY shekara DESC")
        shekarun_shiga = [layi['shekara'] for layi in cursor.fetchall()]

        cursor.execute("SELECT * FROM users WHERE role IN ('teacher','admin') ORDER BY created_at DESC")
        staff = cursor.fetchall()

        return render_template('admin_students.html',
            fannoni=lissafin_fannoni(cursor),
            students=students,
            staff=staff,
            tab=tab,
            error=error,
            success=success,
            active='students',
            sashe_na_dalibi=sashe_na_dalibi,
            ajin_da_aka_zaba=ajin_da_aka_zaba,
            sashen_da_aka_zaba=sashen_da_aka_zaba,
            shekarar_da_aka_zaba=shekarar_da_aka_zaba,
            shekarun_shiga=shekarun_shiga
        )
    finally:
        conn.close()


# Admin Staff Attendance
@app.route('/admin/attendance/<int:staff_id>', methods=['GET', 'POST'])
def admin_attendance(staff_id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        month = request.form['month']
        year = request.form['year']
        days_present = request.form['days_present']
        days_absent = request.form['days_absent']
        cursor.execute(
            "INSERT INTO staff_attendance (staff_id, month, year, days_present, days_absent, recorded_by) VALUES (%s,%s,%s,%s,%s,%s)",
            (staff_id, month, year, days_present, days_absent, session['user_id'])
        )
        conn.commit()
        success = 'Attendance recorded!'

    cursor.execute("SELECT * FROM users WHERE id = %s", (staff_id,))
    staff_member = cursor.fetchone()
    cursor.execute("SELECT * FROM staff_attendance WHERE staff_id = %s ORDER BY id DESC", (staff_id,))
    records = cursor.fetchall()
    conn.close()

    return render_template('admin_attendance.html',
        staff_member=staff_member,
        records=records,
        success=success,
        active='students'
    )

# Delete Student
@app.route('/admin/students/delete/<int:id>')
def delete_student(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM notification_reads WHERE notification_id IN (SELECT id FROM notifications WHERE created_by = %s)", (id,))
        cursor.execute("DELETE FROM notification_reads WHERE user_id = %s", (id,))
        cursor.execute("DELETE FROM notifications WHERE created_by = %s", (id,))
        cursor.execute("DELETE FROM teachers WHERE user_id = %s", (id,))
        cursor.execute("DELETE FROM behaviors WHERE student_id = %s", (id,))
        cursor.execute("DELETE FROM staff_attendance WHERE staff_id = %s", (id,))
        cursor.execute("DELETE FROM results WHERE student_id = %s", (id,))
        cursor.execute("DELETE FROM fees WHERE student_id = %s", (id,))
        cursor.execute("DELETE FROM cbt_results WHERE student_id = %s", (id,))
        cursor.execute("DELETE FROM student_sections WHERE student_id = %s", (id,))
        cursor.execute("DELETE FROM users WHERE id = %s", (id,))
        conn.commit()
    finally:
        conn.close()
    return koma_inda_ka_zo(url_for('admin_students'))


# ── PART B REPLACED ROUTE: admin_teacher_detail ──
@app.route('/admin/staff/view/<int:id>', methods=['GET', 'POST'])
def admin_teacher_detail(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None
        error = None

        cursor.execute("SELECT * FROM users WHERE id = %s", (id,))
        staff_member = cursor.fetchone()

        if request.method == 'POST':
            full_name = request.form['full_name']
            email = request.form['email']
            phone = request.form.get('phone', '')
            subjects = fannoni_daga_form(cursor, request.form)
            qualification = request.form.get('qualification', '')
            assigned_classes = ', '.join(request.form.getlist('assigned_classes'))
            an_zaba = request.form.getlist('assigned_sections')
            assigned_sections = ', '.join(sashe for sashe in JERIN_SASHE if sashe in an_zaba)

            if staff_member['role'] == 'teacher' and not assigned_classes:
                error = 'Give the teacher at least one class and the subjects he teaches in it.'
            else:
                conn.start_transaction()
                try:
                    cursor.execute("UPDATE users SET full_name = %s, email = %s WHERE id = %s", (full_name, email, id))
                    if staff_member['role'] == 'teacher':
                        ajiye_fannonin_malami(cursor, id, request.form)
                    if staff_member['role'] == 'teacher':
                        cursor.execute("SELECT id FROM teachers WHERE user_id = %s", (id,))
                        if cursor.fetchone():
                            cursor.execute(
                                "UPDATE teachers SET phone=%s, subjects=%s, qualification=%s, assigned_classes=%s, assigned_sections=%s WHERE user_id=%s",
                                (phone, subjects, qualification, assigned_classes, assigned_sections, id)
                            )
                        else:
                            cursor.execute(
                                "INSERT INTO teachers (user_id, phone, subjects, qualification, assigned_classes, assigned_sections) "
                                "VALUES (%s, %s, %s, %s, %s, %s)",
                                (id, phone, subjects, qualification, assigned_classes, assigned_sections)
                            )
                    conn.commit()
                    success = 'Details updated successfully!'
                except Exception:
                    conn.rollback()
                    app.logger.exception('teacher update failed')
                    error = 'Could not save the changes. Check that the email is not used by another account.'

        cursor.execute("SELECT * FROM users WHERE id = %s", (id,))
        staff_member = cursor.fetchone()
        cursor.execute("SELECT * FROM teachers WHERE user_id = %s", (id,))
        teacher = cursor.fetchone()

        return render_template('admin_teacher_detail.html',
            fannoni=lissafin_fannoni(cursor),
            fannoni_yanzu=fannoni_malami_mapping(cursor, id),
            classes_yanzu=klassen_malami(cursor, id),
            staff_member=staff_member,
            teacher=teacher,
            success=success,
            error=error,
            active='students'
        )
    finally:
        conn.close()


# ── PART B REPLACED ROUTE: admin_student_detail ──
@app.route('/admin/students/view/<int:id>', methods=['GET', 'POST'])
def admin_student_detail(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None
        error = None

        if request.method == 'POST':
            jerin_sabo = karanta_sashe_da_aji(request.form)
            if not jerin_sabo or len(jerin_sabo) != len(request.form.getlist('sections')):
                error = 'Tick at least one section and choose a class for every ticked section.'
            elif request.form.get('admission_number', '').strip() and not re.fullmatch(r'ASI/\d{4}/\d{3}', request.form.get('admission_number', '').strip()):
                error = 'Admission number must look like ASI/2026/012.'
            else:
                params = [
                    request.form['full_name'],
                    request.form.get('age') or None,
                    request.form.get('guardian_name'),
                    request.form.get('guardian_phone'),
                    request.form.get('guardian_email'),
                    request.form.get('email') or None,
                    request.form.get('address'),
                    request.form.get('admission_date') or None,
                    request.form.get('house'),
                    request.form.get('admission_number', '').strip() or None,
                ]
                passport_update = ""
                if 'passport' in request.files:
                    fayil = request.files['passport']
                    if fayil.filename != '':
                        passport_update = ", passport = %s"
                        params.append(loda_hoto_zuwa_gajimare(fayil))
                params.append(id)

                jerin_tsoho = [(layi['section'], layi['class']) for layi in karanta_sashe_na_dalibi(cursor, id)]
                conn.start_transaction()
                try:
                    cursor.execute(
                        "UPDATE users SET full_name=%s, age=%s, guardian_name=%s, guardian_phone=%s, "
                        "guardian_email=%s, email=%s, address=%s, admission_date=%s, house=%s, admission_number=COALESCE(%s, admission_number)"
                        + passport_update + " WHERE id=%s",
                        tuple(params)
                    )
                    ajiye_sashe_na_dalibi(cursor, id, jerin_sabo)
                    sashe_sun_canza = (jerin_tsoho != jerin_sabo)
                    samar_da_kudin_dalibi(cursor, id, jerin_sabo, sabunta_marasa_biya=sashe_sun_canza)
                    conn.commit()
                    success = 'Student details updated successfully!'
                except Exception:
                    conn.rollback()
                    app.logger.exception('student update failed')
                    error = 'Could not save the changes. Check that the email is not used by another account.'

        cursor.execute("SELECT * FROM users WHERE id = %s", (id,))
        student = cursor.fetchone()
        sashe_na_dalibi = karanta_sashe_na_dalibi(cursor, id)

        return render_template('admin_student_detail.html',
            student=student,
            sashe_na_dalibi=sashe_na_dalibi,
            success=success,
            error=error,
            active='students'
        )
    finally:
        conn.close()


# Admin Results (view only)


# Admin - Principal's Comments
@app.route('/admin/comments', methods=['GET', 'POST'])
def admin_comments():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        student_id = request.form['student_id']
        term = request.form['term']
        academic_session = request.form['session']
        comment = request.form['house_master_comment']

        cursor.execute(
            "SELECT id FROM behaviors WHERE student_id = %s AND term = %s AND session = %s",
            (student_id, term, academic_session)
        )
        existing = cursor.fetchone()

        if existing:
            cursor.execute(
                "UPDATE behaviors SET house_master_comment = %s WHERE id = %s",
                (comment, existing['id'])
            )
        else:
            cursor.execute(
                "INSERT INTO behaviors (student_id, term, session, house_master_comment) VALUES (%s, %s, %s, %s)",
                (student_id, term, academic_session, comment)
            )
        conn.commit()
        success = 'Principal comment saved!'

    cursor.execute("SELECT id, full_name, class FROM users WHERE role='student' ORDER BY full_name")
    students = cursor.fetchall()
    conn.close()

    return render_template('admin_comments.html',
        students=students,
        success=success,
        active='comments'
    )


# Delete Result
@app.route('/admin/results/delete/<int:id>')
def delete_result(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM results WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return koma_inda_ka_zo(url_for('admin_results'))

# Admin Fees route

# Admin Fee Schedule
@app.route('/admin/fee_schedule', methods=['GET', 'POST'])
def admin_fee_schedule():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        student_class = request.form['class']
        section = request.form['section']
        fee_type = request.form['fee_type']
        term = request.form['term']
        academic_session = request.form['session']
        amount = float(request.form['amount'])
        due_date = request.form['due_date']

        try:
            cursor.execute(
                """INSERT INTO fee_schedule (class, section, fee_type, term, session, amount, due_date)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE amount = %s, due_date = %s""",
                (student_class, section, fee_type, term, academic_session, amount, due_date, amount, due_date)
            )
            conn.commit()
            success = 'Fee schedule saved!'
        except Exception as e:
            success = f'Error: {e}'

    cursor.execute("SELECT * FROM fee_schedule ORDER BY class, section, fee_type")
    schedule = cursor.fetchall()
    conn.close()

    return render_template('admin_fee_schedule.html',
        schedule=schedule,
        success=success,
        active='fee_schedule'
    )

# Delete Fee Schedule entry
@app.route('/admin/fee_schedule/delete/<int:id>')
def delete_fee_schedule(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM fee_schedule WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return koma_inda_ka_zo(url_for('admin_fee_schedule'))


# Delete Fee
@app.route('/admin/fees/delete/<int:id>')
def delete_fee(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM fees WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return koma_inda_ka_zo(url_for('admin_fees'))

# Admin Blog
@app.route('/admin/blog', methods=['GET', 'POST'])
def admin_blog():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        title = request.form['title']
        content = request.form['content']
        category = request.form['category']
        author = session['full_name']
        cursor.execute(
            "INSERT INTO blog_posts (title, content, author, category) VALUES (%s, %s, %s, %s)",
            (title, content, author, category)
        )
        conn.commit()
        success = 'Blog post published successfully!'

    cursor.execute("SELECT * FROM blog_posts ORDER BY created_at DESC")
    posts = cursor.fetchall()
    conn.close()

    return render_template('admin_blog.html',
        posts=posts,
        success=success,
        active='blog'
    )

# Delete Blog Post
@app.route('/admin/blog/delete/<int:id>')
def delete_blog(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM blog_posts WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return koma_inda_ka_zo(url_for('admin_blog'))

# Admin Blog View
@app.route('/admin/blog/view')
def admin_blog_view():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    category = request.args.get('category', None)
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    if category:
        cursor.execute(
            "SELECT * FROM blog_posts WHERE category = %s ORDER BY created_at DESC",
            (category,)
        )
    else:
        cursor.execute("SELECT * FROM blog_posts ORDER BY created_at DESC")

    posts = cursor.fetchall()
    conn.close()

    return render_template('admin_blog_view.html',
        posts=posts,
        active_category=category,
        active='blogview'
    )

# Admin Notifications
@app.route('/admin/notifications', methods=['GET', 'POST'])
def admin_notifications():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        title = request.form['title']
        message = request.form['message']
        notif_type = request.form['type']
        cursor.execute(
            "INSERT INTO notifications (title, message, type, created_by) VALUES (%s, %s, %s, %s)",
            (title, message, notif_type, session['user_id'])
        )
        conn.commit()
        success = 'Notification sent successfully!'

    cursor.execute("SELECT * FROM notifications ORDER BY created_at DESC")
    notifications = cursor.fetchall()
    conn.close()

    return render_template('admin_notifications.html',
        notifications=notifications,
        success=success,
        active='notifications'
    )

# Delete Notification
@app.route('/admin/notifications/delete/<int:id>')
def delete_notification(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM notifications WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return koma_inda_ka_zo(url_for('admin_notifications'))

# Admin About
@app.route('/admin/about')
def admin_about():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM school_info WHERE id = 1")
    info = cursor.fetchone()
    conn.close()

    return render_template('admin_about.html',
        info=info,
        active='about'
    )

# ── TEACHER ROUTES ──
@app.route('/teacher')
def teacher_dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    if session['role'] != 'teacher':
        return redirect(url_for('student_dashboard'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM teachers WHERE user_id = %s", (session['user_id'],))
    teacher = cursor.fetchone()
    cursor.execute("SELECT email FROM users WHERE id = %s", (session['user_id'],))
    user = cursor.fetchone()

    assigned_classes_list = []
    total_students_in_classes = 0
    if teacher and teacher['assigned_classes']:
        assigned_classes_list = [c.strip() for c in teacher['assigned_classes'].split(',')]
        placeholders = ','.join(['%s'] * len(assigned_classes_list))
        cursor.execute(
            f"SELECT COUNT(*) as count FROM users WHERE role='student' AND class IN ({placeholders})",
            tuple(assigned_classes_list)
        )
        total_students_in_classes = cursor.fetchone()['count']

    cursor.execute("SELECT current_term, current_session FROM school_info WHERE id = 1")
    current = cursor.fetchone()

    behaviors_recorded = 0
    if assigned_classes_list:
        placeholders = ','.join(['%s'] * len(assigned_classes_list))
        cursor.execute(
            f"""SELECT COUNT(DISTINCT b.student_id) as count FROM behaviors b
                JOIN users u ON b.student_id = u.id
                WHERE u.class IN ({placeholders}) AND b.term = %s AND b.session = %s""",
            tuple(assigned_classes_list) + (current['current_term'], current['current_session'])
        )
        behaviors_recorded = cursor.fetchone()['count']

    conn.close()

    return render_template('teacher_dashboard.html',
        name=session['full_name'],
        teacher=teacher,
        email=user['email'],
        assigned_classes_list=assigned_classes_list,
        total_students=total_students_in_classes,
        behaviors_recorded=behaviors_recorded,
        current_term=current['current_term'],
        current_session=current['current_session'],
        active='dashboard',
        notifications=get_notifications(session['user_id'])
    )


# ── PART B REPLACED ROUTE: teacher_students ──
@app.route('/teacher/students')
def teacher_students():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    class_filter = request.args.get('class_filter', '')
    section_filter = request.args.get('section_filter', '')

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        students = dalibai_na_malami(cursor, session['user_id'], class_filter, section_filter)
    finally:
        conn.close()

    return render_template('teacher_students.html',
        students=students,
        class_filter=class_filter,
        section_filter=section_filter,
        name=session['full_name'],
        active='students'
    )

# Teacher Results
@app.route('/teacher/results')
def teacher_results():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    student_id = request.args.get('student_id', '')
    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2024/2025')
    class_filter = request.args.get('class_filter', '')

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    if student_id:
        cursor.execute(
            "SELECT results.*, users.full_name, users.class FROM results JOIN users ON results.student_id = users.id WHERE results.student_id = %s AND term = %s AND session = %s ORDER BY results.id DESC",
            (student_id, term, academic_session)
        )
    elif class_filter:
        cursor.execute(
            "SELECT results.*, users.full_name, users.class FROM results JOIN users ON results.student_id = users.id WHERE users.class = %s AND term = %s AND session = %s ORDER BY results.id DESC",
            (class_filter, term, academic_session)
        )
    else:
        cursor.execute(
            "SELECT results.*, users.full_name, users.class FROM results JOIN users ON results.student_id = users.id WHERE term = %s AND session = %s ORDER BY results.id DESC",
            (term, academic_session)
        )

    results = cursor.fetchall()
    cursor.execute("SELECT id, full_name, class FROM users WHERE role = 'student'")
    students = cursor.fetchall()
    conn.close()

    return render_template('teacher_results.html',
        results=results,
        students=students,
        term=term,
        class_filter=class_filter,
        selected_student=int(student_id) if student_id else None,
        name=session['full_name'],
        active='results'
    )

# Teacher Comment
@app.route('/teacher/comment', methods=['POST'])
def teacher_comment():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    result_id = request.form['result_id']
    comment = request.form['teacher_comment']
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE results SET teacher_comment = %s WHERE id = %s",
        (comment, result_id)
    )
    conn.commit()
    conn.close()
    return redirect(url_for('teacher_results'))


# ── PART B REPLACED ROUTE: teacher_scores ──


# ── PART B REPLACED ROUTE: teacher_behaviors ──
@app.route('/teacher/behaviors', methods=['GET', 'POST'])
def teacher_behaviors():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None

        if request.method == 'POST':
            student_id = request.form['student_id']
            house = request.form.get('house', '')
            term = request.form['term']
            academic_session = request.form['session']

            if house:
                cursor.execute("UPDATE users SET house = %s WHERE id = %s", (house, student_id))

            fields = ['punctuality', 'class_attendance', 'carrying_out_assignment', 'neatness', 'politeness',
                      'relationship_with_staff', 'attentiveness', 'initiative', 'emotional_stability',
                      'attitude_to_study', 'attitude_to_school', 'attitude_to_property', 'club_and_societies',
                      'game_and_sports', 'manual_skill', 'handwriting', 'times_present', 'times_absent']
            values = [request.form.get(f, 0) for f in fields]
            form_teacher_comment = request.form.get('form_teacher_comment', '')
            house_master_comment = request.form.get('house_master_comment', '')

            cursor.execute("SELECT COUNT(*) as c FROM users WHERE class = (SELECT class FROM users WHERE id = %s)", (student_id,))
            number_in_class = cursor.fetchone()['c']

            cursor.execute(
                f"""INSERT INTO behaviors
                (student_id, term, session, {', '.join(fields)}, number_in_class, form_teacher_comment, house_master_comment)
                VALUES (%s, %s, %s, {', '.join(['%s'] * len(fields))}, %s, %s, %s)""",
                [student_id, term, academic_session] + values + [number_in_class, form_teacher_comment, house_master_comment]
            )
            conn.commit()
            success = 'Behavior record saved!'

        students = dalibai_na_malami(cursor, session['user_id'])

        return render_template('teacher_behaviors.html',
            students=students,
            success=success,
            name=session['full_name'],
            active='behaviors'
        )
    finally:
        conn.close()


# Teacher Profile
@app.route('/teacher/profile', methods=['GET', 'POST'])
def teacher_profile():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        full_name = request.form['full_name']
        phone = request.form['phone']
        subjects = request.form['subjects']
        qualification = request.form['qualification']
        assigned_classes_list = request.form.getlist('assigned_classes')
        assigned_classes = ', '.join(assigned_classes_list)
        cursor.execute(
            "UPDATE users SET full_name = %s WHERE id = %s",
            (full_name, session['user_id'])
        )
        cursor.execute("SELECT id FROM teachers WHERE user_id = %s", (session['user_id'],))
        existing = cursor.fetchone()

        if existing:
            cursor.execute(
                "UPDATE teachers SET phone = %s, subjects = %s, qualification = %s, assigned_classes = %s WHERE user_id = %s",
                (phone, subjects, qualification, assigned_classes, session['user_id'])
            )
        else:
            cursor.execute(
                "INSERT INTO teachers (user_id, phone, subjects, qualification, assigned_classes) VALUES (%s, %s, %s, %s, %s)",
                (session['user_id'], phone, subjects, qualification, assigned_classes)
            )

        conn.commit()
        session['full_name'] = full_name
        success = 'Profile updated successfully!'

    cursor.execute("SELECT * FROM teachers WHERE user_id = %s", (session['user_id'],))
    teacher = cursor.fetchone()
    cursor.execute("SELECT email FROM users WHERE id = %s", (session['user_id'],))
    user = cursor.fetchone()
    conn.close()

    return render_template('teacher_profile.html',
        teacher=teacher,
        email=user['email'],
        name=session['full_name'],
        success=success,
        active='profile'
    )

# Teacher Blog
@app.route('/teacher/blog')
def teacher_blog():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    category = request.args.get('category', None)
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    if category:
        cursor.execute(
            "SELECT * FROM blog_posts WHERE category = %s ORDER BY created_at DESC",
            (category,)
        )
    else:
        cursor.execute("SELECT * FROM blog_posts ORDER BY created_at DESC")

    posts = cursor.fetchall()
    conn.close()

    return render_template('teacher_blog.html',
        posts=posts,
        name=session['full_name'],
        active_category=category,
        active='blog'
    )

# Teacher About
@app.route('/teacher/about')
def teacher_about():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM school_info WHERE id = 1")
    info = cursor.fetchone()
    conn.close()

    return render_template('teacher_about.html',
        info=info,
        name=session['full_name'],
        active='about'
    )

# Teacher FAQs
@app.route('/teacher/faqs')
def teacher_faqs():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    return render_template('teacher_faqs.html',
        name=session['full_name'],
        active='faqs'
    )

# ── EMAIL RESET HELPERS & ROUTES ──
def send_reset_email(to_email, reset_link):
    url = "https://api.brevo.com/v3/smtp/email"

    headers = {
        "accept": "application/json",
        "api-key": BREVO_API_KEY,
        "content-type": "application/json"
    }

    body = f"""
    <html>
    <body style="font-family: Arial, sans-serif; padding: 20px;">
        <div style="max-width: 500px; margin: 0 auto; background: #f8faff; padding: 32px; border-radius: 16px;">
            <h2 style="color: #0d1b3e;">Password Reset Request</h2>
            <p style="color: #4a5a7a;">You requested to reset your Assibyaan Islamic Academy Portal password.</p>
            <p style="color: #4a5a7a;">Click the button below to reset your password:</p>
            <a href="{reset_link}"
               style="display:inline-block; padding:14px 32px;
                      background: linear-gradient(135deg, #1a5ce6, #0d3fa8);
                      color: white; text-decoration: none;
                      border-radius: 10px; font-weight: 600; margin: 16px 0;">
                Reset My Password
            </a>
            <p style="color: #7a8aaa; font-size: 13px;">
                This link expires in 30 minutes.
                If you didn't request this, ignore this email.
            </p>
            <hr style="border: 1px solid #e8eef8; margin: 20px 0;">
            <p style="color: #7a8aaa; font-size: 12px;">
                Assibyaan Islamic Academy — Powered by Jaidatech Ventures
            </p>
        </div>
    </body>
    </html>
    """

    payload = {
        "sender": {"name": "Assibyaan Islamic Academy", "email": MAIL_EMAIL},
        "to": [{"email": to_email}],
        "subject": "Assibyaan Islamic Academy - Password Reset Request",
        "htmlContent": body
    }

    try:
        response = requests.post(url, headers=headers, json=payload)
        if response.status_code in [200, 201]:
            return True
        else:
            print(f"Brevo error: {response.status_code} - {response.text}")
            return False
    except Exception as e:
        print(f"Email error: {e}")
        return False


# Forgot Password route
@app.route('/forgot_password', methods=['GET', 'POST'])
def forgot_password():
    error = None
    success = None
    matches = None

    if request.method == 'POST':
        if 'select_student' in request.form:
            user_id = request.form['select_student']
            conn = get_connection()
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
            user = cursor.fetchone()

            token = secrets.token_urlsafe(32)
            expires_at = datetime.now() + timedelta(minutes=30)
            cursor.execute(
                "INSERT INTO password_resets (email, token, expires_at) VALUES (%s, %s, %s)",
                (user['email'] or user['admission_number'], token, expires_at)
            )
            conn.commit()
            conn.close()

            reset_link = f"{SITE_URL.rstrip('/')}/reset_password/{token}"
            if send_reset_email(user['guardian_email'] or user['email'], reset_link):
                success = f"Reset link sent for {user['full_name']}'s account! Check the email inbox."
            else:
                error = 'Failed to send email. Please try again.'

        else:
            email = request.form['email']
            conn = get_connection()
            cursor = conn.cursor(dictionary=True)

            cursor.execute(
                "SELECT * FROM users WHERE email = %s OR guardian_email = %s",
                (email, email)
            )
            found = cursor.fetchall()
            conn.close()

            if not found:
                error = 'No account found with that email address!'
            elif len(found) == 1:
                user = found[0]
                conn = get_connection()
                cursor = conn.cursor()
                token = secrets.token_urlsafe(32)
                expires_at = datetime.now() + timedelta(minutes=30)
                cursor.execute(
                    "INSERT INTO password_resets (email, token, expires_at) VALUES (%s, %s, %s)",
                    (user['email'] or user['admission_number'], token, expires_at)
                )
                conn.commit()
                conn.close()

                reset_link = f"{SITE_URL.rstrip('/')}/reset_password/{token}"
                if send_reset_email(email, reset_link):
                    success = 'Reset link sent! Check your email inbox.'
                else:
                    error = 'Failed to send email. Please try again.'
            else:
                matches = found

    return render_template('forgot_password.html', error=error, success=success, matches=matches)


# Reset Password route
@app.route('/reset_password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    error = None
    success = None
    valid_token = False

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute(
        "SELECT * FROM password_resets WHERE token = %s AND expires_at > NOW()",
        (token,)
    )
    reset = cursor.fetchone()

    if reset:
        valid_token = True

        if request.method == 'POST':
            password = request.form['password']
            confirm = request.form['confirm_password']

            if password != confirm:
                error = 'Passwords do not match!'
            elif len(password) < 6:
                error = 'Password must be at least 6 characters!'
            else:
                hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())
                cursor.execute(
                    "UPDATE users SET password = %s WHERE email = %s",
                    (hashed.decode('utf-8'), reset['email'])
                )
                cursor.execute(
                    "DELETE FROM password_resets WHERE token = %s",
                    (token,)
                )
                conn.commit()
                success = 'Password reset successfully! You can now login.'
                valid_token = False
    else:
        error = 'Invalid or expired reset link!'

    conn.close()

    return render_template('reset_password.html',
        error=error,
        success=success,
        valid_token=valid_token,
        token=token
    )




# Logout route
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ===== FEES PER SECTION, RESULTS PER SECTION, TEACHER SECTION SCORES =====
# =====================================================================
#  fees_da_results_ta_sashe.py   (Option A: one fee and one result set PER SECTION)
#  Hausa names: sashe = section, kudin = fee, sakamako = result,
#  zabi = choice, jerin = list, aji = class, malami = teacher, dalibi = student.
#
#  DATABASE FIRST (run once on local, then cloud):
#    ALTER TABLE fees   ADD COLUMN section VARCHAR(20) NULL DEFAULT NULL;
#    ALTER TABLE results ADD COLUMN section VARCHAR(20) NULL DEFAULT NULL;
#
#  PART A : helper  samar_da_kudin_dalibi  (REPLACES the old helper with that name)
#  PART B : helper  sashen_malami_da_dalibi (NEW, used by teacher_scores)
#  PART C : routes  (each REPLACES the old route with the same name)
#           fees, results, report_card, admin_fees, admin_results, teacher_scores
# =====================================================================


# ---------------------------------------------------------------------
#  PART A  -  one fee record per section, priced from that section's class
# ---------------------------------------------------------------------
def samar_da_kudin_dalibi(cursor, dalibi_id, jerin, sabunta_marasa_biya=False):
    """jerin = [(section, class), ...].  Makes ONE fee record per section and fee type.
    - Unpaid records of sections the student no longer attends are removed.
    - Old combined records (section empty) that are still unpaid are removed, so nothing is counted twice.
    - Records with a payment are never deleted or changed.
    Returns how many new records were created."""
    if not jerin:
        return 0
    cursor.execute("SELECT current_term, current_session FROM school_info WHERE id = 1")
    yanzu = cursor.fetchone()
    t, s = yanzu['current_term'], yanzu['current_session']

    # 1) remove unpaid records of sections the student no longer attends
    sashen_yanzu = [sashe for sashe, _ in jerin]
    placeholders = ','.join(['%s'] * len(sashen_yanzu))
    cursor.execute(
        "DELETE FROM fees WHERE student_id = %s AND term = %s AND session = %s "
        "AND section IS NOT NULL AND section NOT IN (" + placeholders + ") "
        "AND amount_paid = 0 AND status = 'unpaid'",
        tuple([dalibi_id, t, s] + sashen_yanzu))

    # 2) remove old combined records that have not been paid
    cursor.execute(
        "DELETE FROM fees WHERE student_id = %s AND term = %s AND session = %s "
        "AND section IS NULL AND amount_paid = 0 AND status = 'unpaid'",
        (dalibi_id, t, s))

    an_kirkira = 0
    for sashe, aji in jerin:
        cursor.execute(
            "SELECT * FROM fee_schedule WHERE class = %s AND section = %s AND term = %s AND session = %s",
            (aji, sashe, t, s))
        for f in cursor.fetchall():
            nau_i = f['fee_type']
            kudin = float(f['amount'])
            cursor.execute(
                "SELECT id, amount, status FROM fees WHERE student_id = %s AND term = %s AND session = %s "
                "AND fee_type = %s AND section = %s", (dalibi_id, t, s, nau_i, sashe))
            na_baya = cursor.fetchone()
            if not na_baya:
                cursor.execute(
                    "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date, fee_type, section) "
                    "VALUES (%s, %s, %s, %s, 0, 'unpaid', %s, %s, %s)",
                    (dalibi_id, t, s, kudin, f['due_date'], nau_i, sashe))
                an_kirkira += 1
            elif sabunta_marasa_biya and na_baya['status'] == 'unpaid' and float(na_baya['amount']) != kudin:
                cursor.execute("UPDATE fees SET amount = %s WHERE id = %s", (kudin, na_baya['id']))
    return an_kirkira


# ---------------------------------------------------------------------
#  PART B  -  which section a score belongs to (for the teacher)
# ---------------------------------------------------------------------
def sashen_malami_da_dalibi(cursor, malami_id, dalibi_id, zabi=''):
    """Returns the section for a score. Only sections that BOTH the teacher teaches
    and the student attends count. If there is exactly one, it is used automatically.
    If there are several, the teacher's choice (zabi) must be one of them. Otherwise returns None."""
    cursor.execute("SELECT assigned_sections FROM teachers WHERE user_id = %s", (malami_id,))
    layi = cursor.fetchone() or {}
    sashen_malami = [s.strip() for s in (layi.get('assigned_sections') or '').split(',') if s.strip()]
    cursor.execute("SELECT section FROM student_sections WHERE student_id = %s", (dalibi_id,))
    sashen_dalibi = [r['section'] for r in cursor.fetchall()]
    dace = [s for s in sashen_dalibi if (not sashen_malami or s in sashen_malami)]
    if zabi and zabi in dace:
        return zabi
    if len(dace) == 1:
        return dace[0]
    return None


# ---------------------------------------------------------------------
#  PART C  -  routes
# ---------------------------------------------------------------------

# ===== Student: fees, one section at a time =====


# ===== Student: results, one section at a time (only released terms) =====


# ===== Student: report card for ONE section (only released terms) =====


# ===== Admin: fees (per section) =====
@app.route('/admin/fees', methods=['GET', 'POST'])
def admin_fees():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None

        if request.method == 'POST':
            student_id = request.form['student_id']
            term = request.form['term']
            academic_session = request.form['session']
            amount = float(request.form['amount'])
            amount_paid = float(request.form['amount_paid'])
            due_date = request.form.get('due_date') or None
            fee_type = request.form.get('fee_type', 'school')
            sashe = request.form.get('section', '')
            if sashe not in TSARIN_SASHE:
                sashe = None
            status = 'paid' if amount_paid >= amount else ('partial' if amount_paid > 0 else 'unpaid')
            cursor.execute(
                "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date, fee_type, section) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (student_id, term, academic_session, amount, amount_paid, status, due_date, fee_type, sashe))
            conn.commit()
            success = 'Fee record added successfully!'

        aji = request.args.get('aji', '')
        sashe_f = request.args.get('sashe', '')
        zangon = request.args.get('zangon', '')
        nau = request.args.get('nau', '')
        an_yi_tace = any([aji, sashe_f, zangon, nau])
        fees_rows = []
        if an_yi_tace:
            sharudda, kimomi = [], []
            if aji:
                sharudda.append("ss.class = %s"); kimomi.append(aji)
            if sashe_f:
                sharudda.append("fees.section = %s"); kimomi.append(sashe_f)
            if zangon:
                sharudda.append("fees.session = %s"); kimomi.append(zangon)
            if nau:
                sharudda.append("fees.fee_type = %s"); kimomi.append(nau)
            cursor.execute(
                "SELECT fees.*, users.full_name, ss.class AS class_name, fees.section AS fee_section "
                "FROM fees JOIN users ON fees.student_id = users.id "
                "LEFT JOIN student_sections ss ON ss.student_id = fees.student_id AND ss.section = fees.section "
                "WHERE " + " AND ".join(sharudda) + " ORDER BY users.full_name, fees.term",
                tuple(kimomi))
            fees_rows = cursor.fetchall()

        cursor.execute("SELECT DISTINCT session FROM fees ORDER BY session DESC")
        zangunan = [l['session'] for l in cursor.fetchall()]
        cursor.execute("SELECT id, full_name, class, section FROM users WHERE role = 'student' ORDER BY full_name")
        students = cursor.fetchall()
    finally:
        conn.close()

    return render_template('admin_fees.html',
        fees=fees_rows, students=students, success=success, active='fees',
        an_yi_tace=an_yi_tace, ajin_da_aka_zaba=aji, sashen_da_aka_zaba=sashe_f,
        zangon_da_aka_zaba=zangon, nau_in_da_aka_zaba=nau, zangunan_da_ake_da=zangunan)


# ===== Admin: results (with section column and section filter) =====


# ===== Teacher: Add Scores (saves the section of each score) =====
@app.route('/teacher/scores', methods=['GET', 'POST'])
def teacher_scores():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None
        error = None
        class_filter = request.values.get('class_filter', '')
        section_filter = request.values.get('section_filter', '')

        if request.method == 'POST' and request.form.get('ca1_score', '') != '':
            student_id = request.form['student_id']
            subject = request.form['subject']
            ca1_score = float(request.form['ca1_score'])
            ca2_score = float(request.form['ca2_score'])
            exam_score = float(request.form['exam_score'])
            total_score = ca1_score + ca2_score + exam_score
            term = request.form['term']
            academic_session = request.form['session']
            teacher_comment = request.form.get('teacher_comment', '')
            sashe = sashen_malami_da_dalibi(cursor, session['user_id'], student_id, request.form.get('section', ''))

            if not malami_yana_koyar(cursor, session['user_id'], student_id, subject):
                error = 'You can only enter scores for the subjects assigned to you for this class.'
            elif sashe is None:
                error = 'This student is in more than one section you teach. Please choose the section.'
            else:
                grade = ('A' if total_score >= 75 else 'B' if total_score >= 65 else 'C' if total_score >= 55
                         else 'D' if total_score >= 45 else 'E' if total_score >= 35 else 'F')
                try:
                    cursor.execute(
                        """INSERT INTO results
                        (student_id, subject, ca1_score, ca2_score, exam_score, total_score, grade, term, session, teacher_comment, section)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (student_id, subject, ca1_score, ca2_score, exam_score, total_score, grade, term,
                         academic_session, teacher_comment, sashe))
                    conn.commit()
                    success = f'Scores saved for section {sashe}!'
                except Exception:
                    conn.rollback()
                    error = 'Error saving scores. Please try again.'

        students = dalibai_na_malami(cursor, session['user_id'], class_filter, section_filter)
        cursor.execute(
            "SELECT results.*, users.full_name FROM results JOIN users ON results.student_id = users.id "
            "ORDER BY results.id DESC LIMIT 10")
        recent = cursor.fetchall()

        return render_template('teacher_scores.html',
            fannoni_malami=fannoni_malami_mapping(cursor, session['user_id']),
            students=students, recent=recent, success=success, error=error,
            class_filter=class_filter, section_filter=section_filter,
            name=session['full_name'], active='scores')
    finally:
        conn.close()


# ===== STUDENT PAGES: choose section, term and session =====
# =====================================================================
#  shafin_dalibi.py   (student pages: choose SECTION, TERM and SESSION)
#  Replaces the routes  fees, results, report_card  and adds one helper.
#  Hausa names: sashe = section, zabi = choice, sakamako = result, kudi = fee.
# =====================================================================

TERMS_NA_SHAFI = ['1st', '2nd', '3rd']


def sashen_dalibi_na_shafi(cursor, sid):
    """Sections of a student as rows {section, class}.
    Uses student_sections. If the student is an OLD account with no rows there,
    it reads the old users.section (comma text) and users.class instead."""
    cursor.execute("SELECT section, class FROM student_sections WHERE student_id = %s", (sid,))
    layuka = cursor.fetchall()
    if not layuka:
        cursor.execute("SELECT section, class FROM users WHERE id = %s", (sid,))
        u = cursor.fetchone() or {}
        layuka = [{'section': s.strip(), 'class': u.get('class') or ''}
                  for s in (u.get('section') or '').split(',') if s.strip() in TSARIN_SASHE]
    layuka.sort(key=lambda l: TSARIN_SASHE.index(l['section']) if l['section'] in TSARIN_SASHE else 99)
    return layuka


def zabi_na_sashe(sashen, zabi):
    """The section to show: the one chosen if the student has it, otherwise the first one."""
    jerin = [l['section'] for l in sashen]
    if zabi in jerin:
        return zabi
    return jerin[0] if jerin else ''


# ===== Student: fees (choose section, term and session) =====


# ===== Student: results (choose section, term and session; only released terms) =====
@app.route('/results')
def results():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2025/2026')

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        sashen = sashen_dalibi_na_shafi(cursor, user_id)
        section = zabi_na_sashe(sashen, request.args.get('section', ''))
        aji_na_sashe = next((l['class'] for l in sashen if l['section'] == section), '')

        saki = sakamakon_da_aka_saki(cursor, term, academic_session)
        sessions_all = lissafin_zangunan(cursor)
        student_results, position_str, average = [], 'N/A', 0
        if saki:
            cursor.execute(
                "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s "
                "AND (section = %s OR section IS NULL) ORDER BY subject",
                (user_id, term, academic_session, section))
            student_results = cursor.fetchall()
            cursor.execute(
                """SELECT results.student_id, SUM(results.total_score) AS grand_total
                   FROM results JOIN student_sections ss ON ss.student_id = results.student_id
                        AND ss.section = %s AND ss.class = %s
                   WHERE results.term = %s AND results.session = %s
                   AND (results.section = %s OR results.section IS NULL)
                   GROUP BY results.student_id ORDER BY grand_total DESC""",
                (section, aji_na_sashe, term, academic_session, section))
            rankings = cursor.fetchall()
            for i, rank in enumerate(rankings):
                if rank['student_id'] == user_id:
                    position_str = ['1st', '2nd', '3rd'][i] if i < 3 else f'{i + 1}th'
                    break
            if student_results:
                average = round(sum(r['total_score'] for r in student_results) / len(student_results), 1)
    finally:
        conn.close()

    return render_template('results.html',
        results=student_results, term=term, session=academic_session, sessions_all=sessions_all,
        sections=sashen, section=section, class_name=aji_na_sashe,
        role=session['role'], average=average, position=position_str,
        name=session['full_name'], released=saki, active='results')


# ===== Student: report card for ONE section, term and session (only released terms) =====
@app.route('/report_card')
def report_card():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2025/2026')

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        sashen = sashen_dalibi_na_shafi(cursor, user_id)
        section = zabi_na_sashe(sashen, request.args.get('section', ''))
        aji_na_sashe = next((l['class'] for l in sashen if l['section'] == section), '')

        if not sakamakon_da_aka_saki(cursor, term, academic_session):
            return render_template('results.html',
                results=[], term=term, session=academic_session, role=session['role'],
                sections=sashen, section=section, class_name=aji_na_sashe,
                average=0, position='N/A', name=session['full_name'], released=False,
                error='This report card is not released yet. Please wait for the school.',
                active='results')

        cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
        student = cursor.fetchone()
        cursor.execute(
            "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s "
            "AND (section = %s OR section IS NULL) ORDER BY subject",
            (user_id, term, academic_session, section))
        results_rows = cursor.fetchall()
        cursor.execute("SELECT * FROM school_info WHERE id = 1")
        info = cursor.fetchone()
        cursor.execute("SELECT * FROM terms WHERE term = %s AND session = %s", (term, academic_session))
        term_info = cursor.fetchone()
        cursor.execute("SELECT * FROM behaviors WHERE student_id = %s AND term = %s AND session = %s "
                       "ORDER BY id DESC LIMIT 1", (user_id, term, academic_session))
        behavior = cursor.fetchone()
        cursor.execute(
            """SELECT results.student_id, SUM(results.total_score) AS grand_total
               FROM results JOIN student_sections ss ON ss.student_id = results.student_id
                    AND ss.section = %s AND ss.class = %s
               WHERE results.term = %s AND results.session = %s
               AND (results.section = %s OR results.section IS NULL)
               GROUP BY results.student_id ORDER BY grand_total DESC""",
            (section, aji_na_sashe, term, academic_session, section))
        rankings = cursor.fetchall()
    finally:
        conn.close()

    position_str = 'N/A'
    for i, rank in enumerate(rankings):
        if rank['student_id'] == user_id:
            position_str = ['1st', '2nd', '3rd'][i] if i < 3 else f'{i + 1}th'
            break
    average = round(sum(r['total_score'] for r in results_rows) / len(results_rows), 1) if results_rows else 0
    grand_total = sum(r['total_score'] for r in results_rows) if results_rows else 0

    return render_template('report_card.html',
        student=student, results=results_rows, info=info, term_info=term_info,
        behavior=behavior, term=term, academic_session=academic_session,
        section=section, class_name=aji_na_sashe,
        position=position_str, average=average, grand_total=grand_total,
        number_in_class=len(rankings))

# ===== STUDENT FEES: section, fee type, term and session =====
# ===== SUBJECTS: school list (database) and each teacher's subjects PER CLASS =====
def lissafin_fannoni(cursor):
    """All subjects of the school, sorted A to Z."""
    cursor.execute("SELECT name FROM school_subjects")
    return sorted((layi['name'] for layi in cursor.fetchall()), key=lambda s: s.lower())


def _kebe_aji(aji):
    """Form field name for one class's subject boxes, e.g. subj_Basic_1."""
    return 'subj_' + aji.replace(' ', '_')


def fannoni_daga_form(cursor, form):
    """Short text saved in teachers.subjects, e.g. 'Basic 1: Numeracy; Nursery 1: Arqam'."""
    masu = set(lissafin_fannoni(cursor))
    sassan = []
    for aji in dict.fromkeys(form.getlist('assigned_classes')):
        zabi = [f for f in dict.fromkeys(form.getlist(_kebe_aji(aji))) if f in masu]
        if zabi:
            sassan.append(f"{aji}: {', '.join(zabi)}")
    return '; '.join(sassan)


def ajiye_fannonin_malami(cursor, malami_id, form):
    """Saves the subjects the admin ticked for each class the teacher was given."""
    masu = set(lissafin_fannoni(cursor))
    cursor.execute("DELETE FROM teacher_subjects WHERE user_id = %s", (malami_id,))
    for aji in dict.fromkeys(form.getlist('assigned_classes')):
        for f in dict.fromkeys(form.getlist(_kebe_aji(aji))):
            if f in masu:
                cursor.execute("INSERT INTO teacher_subjects (user_id, class, subject) VALUES (%s, %s, %s)",
                               (malami_id, aji, f))


def fannoni_malami_mapping(cursor, malami_id):
    """{class: [subjects]} for one teacher, only subjects still in the school list, sorted."""
    cursor.execute(
        "SELECT ts.class, ts.subject FROM teacher_subjects ts JOIN school_subjects ss ON ss.name = ts.subject "
        "WHERE ts.user_id = %s", (malami_id,))
    mapping = {}
    for layi in cursor.fetchall():
        mapping.setdefault(layi['class'], []).append(layi['subject'])
    for aji in mapping:
        mapping[aji].sort(key=lambda s: s.lower())
    return mapping


def klassen_malami(cursor, malami_id):
    """The classes the admin gave this teacher."""
    cursor.execute("SELECT assigned_classes FROM teachers WHERE user_id = %s", (malami_id,))
    layi = cursor.fetchone() or {}
    return [c.strip() for c in (layi.get('assigned_classes') or '').split(',') if c.strip()]


def malami_yana_koyar(cursor, malami_id, dalibi_id, subject):
    """True only if the teacher teaches this subject in one of the student's classes."""
    cursor.execute(
        "SELECT 1 AS ok FROM teacher_subjects ts JOIN student_sections ss ON ss.class = ts.class "
        "WHERE ts.user_id = %s AND ss.student_id = %s AND ts.subject = %s",
        (malami_id, dalibi_id, subject))
    return cursor.fetchone() is not None


# ===== ADMISSION NUMBERS: reuse the smallest free number of the year =====
def lamba_shiga_ta_gaba(cursor, shekara):
    """Returns the smallest admission number not used in this year.
    Example: 001-011 used and 012 deleted -> the next student gets ASI/2026/012."""
    cursor.execute("SELECT admission_number FROM users WHERE admission_number LIKE %s",
                   (f'ASI/{shekara}/%',))
    an_yi_amfani = set()
    for layi in cursor.fetchall():
        try:
            an_yi_amfani.add(int(layi['admission_number'].split('/')[-1]))
        except (ValueError, AttributeError):
            pass
    lamba = 1
    while lamba in an_yi_amfani:
        lamba += 1
    return f'ASI/{shekara}/{lamba:03d}'


# ===== SESSION LIST (automatic) =====
FARKO_ZANGO = '2024/2025'      # the first session the school used the portal


def zango_na_gaba(zango):
    """'2025/2026' -> '2026/2027'"""
    shekara = int(zango[:4])
    return f'{shekara + 1}/{shekara + 2}'


def lissafin_zangunan(cursor):
    """Every session from the first one up to the newest one.
    A new session appears AUTOMATICALLY as soon as the 3rd Term of the session before it is released
    (for example 2024/2025 3rd Term released -> 2025/2026 appears)."""
    cursor.execute("SELECT current_session FROM school_info WHERE id = 1")
    layi = cursor.fetchone()
    yanzu = (layi['current_session'] if layi else None) or FARKO_ZANGO

    cursor.execute(
        "SELECT session FROM term_release UNION SELECT session FROM fees "
        "UNION SELECT session FROM results UNION SELECT session FROM promotion_runs")
    sun_fito = {r['session'] for r in cursor.fetchall() if r['session']}
    sun_fito.add(yanzu)

    # a session whose 3rd Term is released opens the next session
    cursor.execute("SELECT session FROM term_release WHERE term = '3rd' AND released = 1")
    for r in cursor.fetchall():
        sun_fito.add(zango_na_gaba(r['session']))

    shekaru = [int(s[:4]) for s in sun_fito if re.fullmatch(r'\d{4}/\d{4}', s)]
    farko = min([int(FARKO_ZANGO[:4])] + shekaru)
    karshe = max(shekaru)
    return [f'{y}/{y + 1}' for y in range(farko, karshe + 1)]


from urllib.parse import urlparse


def koma_inda_ka_zo(tsoho):
    """After an action (delete, etc.) return to the SAME page with its filters.
    Only a page on this same site is used; otherwise the default page `tsoho` is used."""
    ref = request.referrer
    if ref:
        p = urlparse(ref)
        if p.netloc == request.host and p.path.startswith('/'):
            return redirect(p.path + (('?' + p.query) if p.query else ''))
    return redirect(tsoho)


@app.route('/fees')
def fees():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        sashen = sashen_dalibi_na_shafi(cursor, user_id)
        section = zabi_na_sashe(sashen, request.args.get('section', ''))
        term = request.args.get('term', '')
        sess = request.args.get('session', '')
        nau = request.args.get('nau', '')
        if term not in TERMS_NA_SHAFI:
            term = ''
        if nau not in ('school', 'exam'):
            nau = ''

        sharudda = ["student_id = %s", "(section = %s OR section IS NULL)"]
        kimomi = [user_id, section]
        if term:
            sharudda.append("term = %s"); kimomi.append(term)
        if sess:
            sharudda.append("session = %s"); kimomi.append(sess)
        if nau:
            sharudda.append("fee_type = %s"); kimomi.append(nau)
        cursor.execute("SELECT * FROM fees WHERE " + " AND ".join(sharudda) +
                       " ORDER BY session DESC, term, fee_type", tuple(kimomi))
        fees_rows = cursor.fetchall()

        zangunan = lissafin_zangunan(cursor)
    finally:
        conn.close()

    total_amount = sum(f['amount'] for f in fees_rows)
    total_paid = sum(f['amount_paid'] for f in fees_rows)

    return render_template('fees.html',
        fees=fees_rows, sections=sashen, section=section,
        term=term, session_f=sess, nau=nau, zangunan=zangunan,
        role=session['role'], name=session['full_name'],
        total_amount=total_amount, total_paid=total_paid,
        total_balance=total_amount - total_paid, active='fees')

@app.route('/admin/faqs')
def admin_faqs():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    return render_template('admin_faqs.html', name=session['full_name'], active='faqs')


# ===== RESULTS: admin filters and edit, teacher edit =====
# =====================================================================
#  results_edit.py  -  REPLACES the old  admin_results  route in app.py and ADDS:
#    admin_result_edit   (admin edits any score)
#    teacher_result_edit (teacher edits a score in a section they teach)
#  Hausa names: maki = total, daraja = grade, gyara = edit, sashe = section.
# =====================================================================


def lissafa_maki_da_daraja(ca1, ca2, exam):
    """Checks the three scores and returns (total, grade). Raises ValueError if a score is out of range."""
    if not (0 <= ca1 <= 20 and 0 <= ca2 <= 20 and 0 <= exam <= 60):
        raise ValueError('CA1 and CA2 must be between 0 and 20, and Exam between 0 and 60.')
    maki = ca1 + ca2 + exam
    if maki >= 75: daraja = 'A'
    elif maki >= 65: daraja = 'B'
    elif maki >= 55: daraja = 'C'
    elif maki >= 45: daraja = 'D'
    elif maki >= 35: daraja = 'E'
    else: daraja = 'F'
    return maki, daraja


def sashen_malami_gyara(cursor, teacher_user_id):
    """Sections this teacher is assigned to."""
    cursor.execute("SELECT assigned_sections FROM teachers WHERE user_id = %s", (teacher_user_id,))
    layi = cursor.fetchone() or {}
    return [s.strip() for s in (layi.get('assigned_sections') or '').split(',') if s.strip()]


# ===== Admin: results with filters (student, class, section, term, session) =====
@app.route('/admin/results')
def admin_results():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    dalibi = request.args.get('dalibi', '')
    aji = request.args.get('aji', '')
    sashe = request.args.get('sashe', '')
    term = request.args.get('term', '')
    zangon = request.args.get('zangon', '')
    an_yi_tace = any([dalibi, aji, sashe, term, zangon])

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        results_rows = []
        if an_yi_tace:
            sharudda, kimomi = [], []
            if dalibi:
                sharudda.append("results.student_id = %s"); kimomi.append(dalibi)
            if aji:
                sharudda.append("COALESCE(ss.class, users.class) = %s"); kimomi.append(aji)
            if sashe:
                sharudda.append("results.section = %s"); kimomi.append(sashe)
            if term:
                sharudda.append("results.term = %s"); kimomi.append(term)
            if zangon:
                sharudda.append("results.session = %s"); kimomi.append(zangon)
            cursor.execute(
                "SELECT results.*, users.full_name, COALESCE(ss.class, users.class) AS class_name "
                "FROM results JOIN users ON users.id = results.student_id "
                "LEFT JOIN student_sections ss ON ss.student_id = results.student_id AND ss.section = results.section "
                "WHERE " + " AND ".join(sharudda) +
                " ORDER BY users.full_name, results.session DESC, results.term, results.subject",
                tuple(kimomi))
            results_rows = cursor.fetchall()

        cursor.execute("SELECT id, full_name, class, section FROM users WHERE role = 'student' ORDER BY full_name")
        students = cursor.fetchall()
        sessions_all = lissafin_zangunan(cursor)
    finally:
        conn.close()

    return render_template('admin_results.html',
        results=results_rows, students=students, sessions_all=sessions_all,
        an_yi_tace=an_yi_tace, sections=TSARIN_SASHE,
        f_dalibi=dalibi, f_aji=aji, f_sashe=sashe, f_term=term, f_zangon=zangon,
        back=request.full_path, active='results')


# ===== Admin: edit any score =====
@app.route('/admin/results/edit/<int:id>', methods=['GET', 'POST'])
def admin_result_edit(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    return _gyara_sakamako(id, 'admin', request.values.get('back', '/admin/results'))


# ===== Teacher: edit a score in a section the teacher teaches =====
@app.route('/teacher/scores/edit/<int:id>', methods=['GET', 'POST'])
def teacher_result_edit(id):
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))
    return _gyara_sakamako(id, 'teacher', '/teacher/scores')


def _gyara_sakamako(id, role, back):
    """Shared edit page. Admin can edit any result; a teacher only results in their own sections."""
    if not (back.startswith("/admin/") or back.startswith("/teacher/")):
        back = "/admin/results" if role == "admin" else "/teacher/scores"
    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT results.*, users.full_name, COALESCE(ss.class, users.class) AS class_name "
            "FROM results JOIN users ON users.id = results.student_id "
            "LEFT JOIN student_sections ss ON ss.student_id = results.student_id AND ss.section = results.section "
            "WHERE results.id = %s", (id,))
        sakamako = cursor.fetchone()
        if not sakamako:
            return redirect(back)

        if role == 'teacher':
            sashen = sashen_malami_gyara(cursor, session['user_id'])
            if sakamako['section'] not in sashen:
                return redirect(back)

        error = None
        success = None
        if request.method == 'POST':
            try:
                ca1 = float(request.form['ca1_score'])
                ca2 = float(request.form['ca2_score'])
                exam = float(request.form['exam_score'])
                maki, daraja = lissafa_maki_da_daraja(ca1, ca2, exam)
                comment = request.form.get('teacher_comment', '')
                conn.start_transaction()
                cursor.execute(
                    "UPDATE results SET ca1_score = %s, ca2_score = %s, exam_score = %s, "
                    "total_score = %s, grade = %s, teacher_comment = %s WHERE id = %s",
                    (ca1, ca2, exam, maki, daraja, comment, id))
                conn.commit()
                success = f'Score updated. Total {maki}, grade {daraja}.'
                cursor.execute(
                    "SELECT results.*, users.full_name, COALESCE(ss.class, users.class) AS class_name "
                    "FROM results JOIN users ON users.id = results.student_id "
                    "LEFT JOIN student_sections ss ON ss.student_id = results.student_id AND ss.section = results.section "
                    "WHERE results.id = %s", (id,))
                sakamako = cursor.fetchone()
            except ValueError as e:
                conn.rollback()
                error = str(e)
            except (KeyError, TypeError):
                conn.rollback()
                error = 'Please fill in all the scores.'
    finally:
        conn.close()

    return render_template('score_edit.html', r=sakamako, role=role, back=back,
                           error=error, success=success, active='results' if role == 'admin' else 'scores')

# ===== ADMIN: add or remove subjects of the school =====
@app.route('/admin/subjects', methods=['GET', 'POST'])
def admin_subjects():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    try:
        cursor = conn.cursor(dictionary=True)
        success = None
        error = None
        if request.method == 'POST':
            aiki = request.form.get('action', '')
            if aiki == 'add':
                sunan = ' '.join(request.form.get('name', '').split())
                if not sunan or len(sunan) > 60:
                    error = 'Type the subject name (up to 60 letters).'
                else:
                    cursor.execute("SELECT 1 AS ok FROM school_subjects WHERE LOWER(name) = LOWER(%s)", (sunan,))
                    if cursor.fetchone():
                        error = f'"{sunan}" is already in the list.'
                    else:
                        cursor.execute("INSERT INTO school_subjects (name) VALUES (%s)", (sunan,))
                        conn.commit()
                        success = f'"{sunan}" added. It now appears in the staff forms.'
            elif aiki == 'delete':
                sunan = request.form.get('name', '')
                cursor.execute("DELETE FROM teacher_subjects WHERE subject = %s", (sunan,))
                cursor.execute("DELETE FROM school_subjects WHERE name = %s", (sunan,))
                conn.commit()
                success = f'"{sunan}" removed from the list and from every teacher.'
        return render_template('admin_subjects.html',
            subjects=lissafin_fannoni(cursor), success=success, error=error, active='subjects')
    finally:
        conn.close()


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)