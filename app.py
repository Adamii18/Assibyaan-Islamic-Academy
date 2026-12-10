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
from datetime import timedelta, datetime
from flask import Flask, render_template, request, redirect, url_for, session
from config import SECRET_KEY, PAYSTACK_SECRET_KEY, PAYSTACK_PUBLIC_KEY, PAYSTACK_SUBACCOUNT, SITE_URL
from database import get_connection 
import bcrypt
import requests
import os
app = Flask(__name__, static_folder='static', static_url_path='/static')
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
        identifier = request.form['email']  # keeping form field name 'email' to avoid template changes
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

        # Try matching as admission number first (students), then as email (teachers/admins)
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



# Student Dashboard route
@app.route('/dashboard')
def student_dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
    student = cursor.fetchone()

    cursor.execute("SELECT current_term, current_session FROM school_info WHERE id = 1")
    current = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s",
        (user_id, current['current_term'], current['current_session'])
    )
    current_results = cursor.fetchall()

    average = 0
    if current_results:
        average = round(sum(r['total_score'] for r in current_results) / len(current_results), 1)

    cursor.execute(
        "SELECT SUM(amount - amount_paid) as balance FROM fees WHERE student_id = %s AND status != 'paid'",
        (user_id,)
    )
    balance_row = cursor.fetchone()
    total_balance = balance_row['balance'] or 0

    conn.close()

    return render_template('dashboard.html',
        name=session['full_name'],
        role=session['role'],
        student=student,
        current_term=current['current_term'],
        current_session=current['current_session'],
        subjects_count=len(current_results),
        average=average,
        total_balance=total_balance,
        active='dashboard',
        notifications=get_notifications(user_id)
    )


# Results route (Student)
@app.route('/results')
def results():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2025/2026')
    user_id = session['user_id']

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
    student = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s ORDER BY subject",
        (user_id, term, academic_session)
    )
    student_results = cursor.fetchall()

    cursor.execute(
        """SELECT results.student_id, SUM(results.total_score) as grand_total
           FROM results
           JOIN users ON results.student_id = users.id
           WHERE results.term = %s AND results.session = %s AND users.class = %s
           GROUP BY results.student_id ORDER BY grand_total DESC""",
        (term, academic_session, student['class'])
    )
    rankings = cursor.fetchall()
    conn.close()

    position = 0
    for i, rank in enumerate(rankings):
        if rank['student_id'] == user_id:
            position = i + 1
            break

    if position == 1:
        position_str = '1st'
    elif position == 2:
        position_str = '2nd'
    elif position == 3:
        position_str = '3rd'
    else:
        position_str = f'{position}th' if position else 'N/A'

    average = 0
    if student_results:
        average = round(sum(r['total_score'] for r in student_results) / len(student_results), 1)

    return render_template('results.html',
        results=student_results,
        term=term,
        session=academic_session,
        role=session['role'],
        average=average,
        position=position_str,
        name=session['full_name'],
        active='results'
    )


# Report Card route
@app.route('/report_card')
def report_card():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2025/2026')
    user_id = session['user_id']

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
    student = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s ORDER BY subject",
        (user_id, term, academic_session)
    )
    results = cursor.fetchall()

    cursor.execute("SELECT * FROM school_info WHERE id = 1")
    info = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM terms WHERE term = %s AND session = %s",
        (term, academic_session)
    )
    term_info = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM behaviors WHERE student_id = %s AND term = %s AND session = %s ORDER BY id DESC LIMIT 1",
        (user_id, term, academic_session)
    )
    behavior = cursor.fetchone()

    # Position calculation among students in same class
    cursor.execute(
        """SELECT results.student_id, SUM(results.total_score) as grand_total
           FROM results
           JOIN users ON results.student_id = users.id
           WHERE results.term = %s AND results.session = %s AND users.class = %s
           GROUP BY results.student_id ORDER BY grand_total DESC""",
        (term, academic_session, student['class'])
    )
    rankings = cursor.fetchall()
    conn.close()

    position = 0
    for i, rank in enumerate(rankings):
        if rank['student_id'] == user_id:
            position = i + 1
            break

    if position == 1:
        position_str = '1st'
    elif position == 2:
        position_str = '2nd'
    elif position == 3:
        position_str = '3rd'
    else:
        position_str = f'{position}th'

    average = 0
    if results:
        average = round(sum(r['total_score'] for r in results) / len(results), 1)

    grand_total = sum(r['total_score'] for r in results) if results else 0

    return render_template('report_card.html',
        student=student,
        results=results,
        info=info,
        term_info=term_info,
        behavior=behavior,
        term=term,
        academic_session=academic_session,
        position=position_str,
        average=average,
        grand_total=grand_total,
        number_in_class=len(rankings)
    )





# Fees route
@app.route('/fees')
def fees():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session['user_id']
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM fees WHERE student_id = %s ORDER BY term", (user_id,))
    fees = cursor.fetchall()
    conn.close()

    total_amount = sum(f['amount'] for f in fees)
    total_paid = sum(f['amount_paid'] for f in fees)
    total_balance = total_amount - total_paid

    return render_template('fees.html',
        fees=fees,
        role=session['role'],
        name=session['full_name'],
        total_amount=total_amount,
        total_paid=total_paid,
        total_balance=total_balance,
        active='fees'
    )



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


# Backfill fees for existing students based on current schedule
@app.route('/admin/backfill_fees')
def backfill_fees():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT id, class, section FROM users WHERE role = 'student'")
    students = cursor.fetchall()

    count = 0
    for s in students:
        cursor.execute("SELECT current_term, current_session FROM school_info WHERE id = 1")
        current = cursor.fetchone()

        student_sections = [sec.strip() for sec in (s['section'] or '').split(',')]
        combined = {}
        for sec in student_sections:
            cursor.execute(
                "SELECT * FROM fee_schedule WHERE class = %s AND section = %s AND term = %s AND session = %s",
                (s['class'], sec, current['current_term'], current['current_session'])
            )
            matching = cursor.fetchall()
            for f in matching:
                key = f['fee_type']
                if key not in combined:
                    combined[key] = {'amount': 0, 'due_date': f['due_date'], 'term': f['term'], 'session': f['session']}
                combined[key]['amount'] += float(f['amount'])

        for fee_type, data in combined.items():
            cursor.execute(
                "SELECT id FROM fees WHERE student_id = %s AND term = %s AND session = %s AND fee_type = %s",
                (s['id'], data['term'], data['session'], fee_type)
            )
            already_exists = cursor.fetchone()
            if not already_exists:
                cursor.execute(
                    "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date, fee_type) VALUES (%s,%s,%s,%s,0,'unpaid',%s,%s)",
                    (s['id'], data['term'], data['session'], data['amount'], data['due_date'], fee_type)
                )
                count += 1
    conn.commit()
    conn.close()

    return f"<h2 style='font-family:sans-serif; padding:40px;'>✅ Backfill complete! {count} new fee records created for existing students.<br><br><a href='/admin'>← Back to Admin Dashboard</a></h2>"


# My Teachers route (Student)
@app.route('/my_teachers')
def my_teachers():
    if 'user_id' not in session or session['role'] != 'student':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT class FROM users WHERE id = %s", (session['user_id'],))
    student = cursor.fetchone()
    student_class = student['class'] if student else ''

    cursor.execute("""
        SELECT users.full_name, users.email, teachers.phone, teachers.subjects,
               teachers.qualification, teachers.assigned_classes
        FROM teachers
        JOIN users ON teachers.user_id = users.id
        WHERE teachers.assigned_classes LIKE %s
    """, (f'%{student_class}%',))
    teachers_list = cursor.fetchall()
    conn.close()

    return render_template('my_teachers.html',
        teachers_list=teachers_list,
        student_class=student_class,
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
        "callback_url": "http://127.0.0.1:5000/verify_payment",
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

# Verify Payment route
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
# Admin Dashboard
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

# Admin Students / Staff
@app.route('/admin/students', methods=['GET', 'POST'])
def admin_students():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    success = None
    tab = request.args.get('tab', 'students')

    if request.method == 'POST':
        member_type = request.form.get('member_type')
        full_name = request.form['full_name']
        email = request.form['email']
        password = request.form['password']
        hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())

        if member_type == 'student':
            student_class = request.form.get('class')
            section_list = request.form.getlist('section')
            section = ', '.join(section_list)
            age = request.form.get('age')
            guardian_name = request.form.get('guardian_name')
            guardian_phone = request.form.get('guardian_phone')
            guardian_email = request.form.get('guardian_email')
            address = request.form.get('address')
            admission_date = request.form.get('admission_date')

            passport_filename = 'default.png'
            if 'passport' in request.files:
                fayil = request.files['passport']
                if fayil.filename != '':
                    passport_filename = loda_hoto_zuwa_gajimare(fayil)


            

            try:

                # Generate next admission number
                cursor.execute("SELECT admission_number FROM users WHERE admission_number IS NOT NULL ORDER BY id DESC LIMIT 1")
                last = cursor.fetchone()
                current_year = datetime.now().year
                if last and last['admission_number']:
                    last_num = int(last['admission_number'].split('/')[-1])
                    next_num = last_num + 1
                else:
                    next_num = 1
                admission_number = f"ASI/{current_year}/{next_num:03d}"


                cursor.execute(
                """INSERT INTO users
                (full_name, email, password, role, passport, class, section, age,
                guardian_name, guardian_phone, guardian_email, address, admission_date, admission_number)
                VALUES (%s,%s,%s,'student',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (full_name, email, hashed.decode('utf-8'), passport_filename, student_class,
                section, age, guardian_name, guardian_phone, guardian_email, address, admission_date, admission_number)
                )
                conn.commit()
                new_student_id = cursor.lastrowid

# Auto-generate fee records from the fee schedule matching this student's class/section
                combined_fees = {}
                for sec in section_list:
                    cursor.execute(
                        "SELECT * FROM fee_schedule WHERE class = %s AND section = %s",
                        (student_class, sec)
                    )
                    matching = cursor.fetchall()
                    for f in matching:
                        key = (f['fee_type'], f['term'], f['session'])
                        if key not in combined_fees:
                            combined_fees[key] = {'amount': 0, 'due_date': f['due_date']}
                        combined_fees[key]['amount'] += float(f['amount'])

                for (fee_type, term, sess), data in combined_fees.items():
                    cursor.execute(
                        "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date, fee_type) VALUES (%s,%s,%s,%s,0,'unpaid',%s,%s)",
                        (new_student_id, term, sess, data['amount'], data['due_date'], fee_type)
                    )
                conn.commit()

                success = f'Student {full_name} enrolled successfully! Admission Number: {admission_number} — please share this with the guardian, it is their login username.'

            except Exception as e:
                error = 'Email already exists or invalid data!'
            tab = 'students'

        elif member_type == 'staff':
            role = request.form.get('role')
            subjects = ', '.join(request.form.getlist('subjects'))
            phone = request.form.get('phone', '')
            assigned_classes_list = request.form.getlist('assigned_classes')
            assigned_classes = ', '.join(assigned_classes_list)

            try:
                cursor.execute(
                    "INSERT INTO users (full_name, email, password, role) VALUES (%s, %s, %s, %s)",
                    (full_name, email, hashed.decode('utf-8'), role)
                )
                conn.commit()
                new_staff_id = cursor.lastrowid

                if role == 'teacher':
                    cursor.execute(
                        "INSERT INTO teachers (user_id, phone, subjects, qualification, assigned_classes) VALUES (%s, %s, %s, %s, %s)",
                        (new_staff_id, phone, subjects, '', assigned_classes)
                    )
                    conn.commit()

                success = f'Staff {full_name} added successfully!'
            except Exception as e:
                error = 'Email already exists!'
            tab = 'staff'

    ajin_da_aka_zaba = request.args.get('aji', '')
    sashen_da_aka_zaba = request.args.get('sashe', '')
    shekarar_da_aka_zaba = request.args.get('shekara', '')

    sharudda = ["role = 'student'"]
    kimomi = []

    if ajin_da_aka_zaba:
        sharudda.append("class = %s")
        kimomi.append(ajin_da_aka_zaba)
    if sashen_da_aka_zaba:
        sharudda.append("section LIKE %s")
        kimomi.append(f"%{sashen_da_aka_zaba}%")
    if shekarar_da_aka_zaba:
        sharudda.append("YEAR(admission_date) = %s")
        kimomi.append(shekarar_da_aka_zaba)

    tambayar_dalibai = "SELECT * FROM users WHERE " + " AND ".join(sharudda) + " ORDER BY created_at DESC"
    cursor.execute(tambayar_dalibai, tuple(kimomi))
    students = cursor.fetchall()

    cursor.execute("SELECT DISTINCT YEAR(admission_date) AS shekara FROM users WHERE role = 'student' AND admission_date IS NOT NULL ORDER BY shekara DESC")
    shekarun_shiga = [layi['shekara'] for layi in cursor.fetchall()]
    cursor.execute("SELECT * FROM users WHERE role IN ('teacher','admin') ORDER BY created_at DESC")
    staff = cursor.fetchall()
    conn.close()

    return render_template('admin_students.html',
        students=students,
        staff=staff,
        tab=tab,
        error=error,
        success=success,
        active='students',
        ajin_da_aka_zaba=ajin_da_aka_zaba,
        sashen_da_aka_zaba=sashen_da_aka_zaba,
        shekarar_da_aka_zaba=shekarar_da_aka_zaba,
        shekarun_shiga=shekarun_shiga
    )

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
        cursor.execute("DELETE FROM users WHERE id = %s", (id,))
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('admin_students'))


# Admin - View/Edit Teacher Details
@app.route('/admin/staff/view/<int:id>', methods=['GET', 'POST'])
def admin_teacher_detail(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        full_name = request.form['full_name']
        email = request.form['email']
        phone = request.form.get('phone', '')
        subjects = ', '.join(request.form.getlist('subjects'))
        qualification = request.form.get('qualification', '')
        assigned_classes_list = request.form.getlist('assigned_classes')
        assigned_classes = ', '.join(assigned_classes_list)

        cursor.execute("UPDATE users SET full_name = %s, email = %s WHERE id = %s", (full_name, email, id))

        cursor.execute("SELECT id FROM teachers WHERE user_id = %s", (id,))
        existing = cursor.fetchone()
        if existing:
            cursor.execute(
                "UPDATE teachers SET phone=%s, subjects=%s, qualification=%s, assigned_classes=%s WHERE user_id=%s",
                (phone, subjects, qualification, assigned_classes, id)
            )
        else:
            cursor.execute(
                "INSERT INTO teachers (user_id, phone, subjects, qualification, assigned_classes) VALUES (%s,%s,%s,%s,%s)",
                (id, phone, subjects, qualification, assigned_classes)
            )
        conn.commit()
        success = 'Teacher details updated successfully!'

    cursor.execute("SELECT * FROM users WHERE id = %s", (id,))
    staff_member = cursor.fetchone()
    cursor.execute("SELECT * FROM teachers WHERE user_id = %s", (id,))
    teacher = cursor.fetchone()
    conn.close()

    return render_template('admin_teacher_detail.html',
        staff_member=staff_member,
        teacher=teacher,
        success=success,
        active='students'
    )




# Admin - View/Edit Student Details
@app.route('/admin/students/view/<int:id>', methods=['GET', 'POST'])
def admin_student_detail(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        full_name = request.form['full_name']
        age = request.form.get('age') or None
        student_class = request.form['class']
        section_list = request.form.getlist('section')
        section = ', '.join(section_list)
        guardian_name = request.form.get('guardian_name')
        guardian_phone = request.form.get('guardian_phone')
        guardian_email = request.form.get('guardian_email')
        email = request.form.get('email')
        address = request.form.get('address')
        admission_date = request.form.get('admission_date') or None
        house = request.form.get('house')

        passport_update = ""
        params = [full_name, age, student_class, section, guardian_name,
                  guardian_phone, guardian_email, email, address, admission_date, house]

        if 'passport' in request.files:
            file = request.files['passport']
            if file.filename != '':
                passport_filename = loda_hoto_zuwa_gajimare(file)
                passport_update = ", passport = %s"
                params.append(passport_filename)

        params.append(id)

        cursor.execute(
            f"""UPDATE users SET full_name=%s, age=%s, class=%s, section=%s,
            guardian_name=%s, guardian_phone=%s, guardian_email=%s, email=%s,
            address=%s, admission_date=%s, house=%s{passport_update} WHERE id=%s""",
            tuple(params)
        )
        conn.commit()
        success = 'Student details updated successfully!'

    cursor.execute("SELECT * FROM users WHERE id = %s", (id,))
    student = cursor.fetchone()
    conn.close()

    return render_template('admin_student_detail.html',
        student=student,
        success=success,
        active='students'
    )



# Admin Results (view only)
@app.route('/admin/results')
def admin_results():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT results.*, users.full_name FROM results JOIN users ON results.student_id = users.id ORDER BY results.id DESC")
    results = cursor.fetchall()
    conn.close()

    return render_template('admin_results.html',
        results=results,
        active='results'
    )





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
    return redirect(url_for('admin_results'))

# Admin Fees
@app.route('/admin/fees', methods=['GET', 'POST'])
def admin_fees():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    # Initialize filters for both GET and POST requests.
    ajin_da_aka_zaba = request.args.get('aji', '')
    sashen_da_aka_zaba = request.args.get('sashe', '')
    zangon_da_aka_zaba = request.args.get('zangon', '')
    nau_in_da_aka_zaba = request.args.get('nau', '')

    if request.method == 'POST':
        student_id = request.form['student_id']
        term = request.form['term']
        academic_session = request.form['session']
        amount = float(request.form['amount'])
        amount_paid = float(request.form['amount_paid'])
        due_date = request.form['due_date']

        if amount_paid >= amount:
            status = 'paid'
        elif amount_paid > 0:
            status = 'partial'
        else:
            status = 'unpaid'

        fee_type = request.form.get('fee_type', 'school')
        cursor.execute(
            "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date, fee_type) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (student_id, term, academic_session, amount, amount_paid, status, due_date, fee_type)
        )
        conn.commit()
        success = 'Fee record added successfully!'

    an_yi_tace = any([ajin_da_aka_zaba, sashen_da_aka_zaba, zangon_da_aka_zaba, nau_in_da_aka_zaba])
    fees = []

    if an_yi_tace:
        sharudda = []
        kimomi = []
        if ajin_da_aka_zaba:
            sharudda.append("users.class = %s")
            kimomi.append(ajin_da_aka_zaba)
        if sashen_da_aka_zaba:
            sharudda.append("users.section LIKE %s")
            kimomi.append(f"%{sashen_da_aka_zaba}%")
        if zangon_da_aka_zaba:
            sharudda.append("fees.session = %s")
            kimomi.append(zangon_da_aka_zaba)
        if nau_in_da_aka_zaba:
            sharudda.append("fees.fee_type = %s")
            kimomi.append(nau_in_da_aka_zaba)

        tambaya = ("SELECT fees.*, users.full_name, users.class, users.section "
                   "FROM fees JOIN users ON fees.student_id = users.id "
                   "WHERE " + " AND ".join(sharudda) +
                   " ORDER BY users.full_name, fees.term")
        cursor.execute(tambaya, tuple(kimomi))
        fees = cursor.fetchall()

    cursor.execute("SELECT DISTINCT session FROM fees ORDER BY session DESC")
    zangunan_da_ake_da = [layi['session'] for layi in cursor.fetchall()]
    cursor.execute("SELECT id, full_name FROM users WHERE role = 'student'")
    students = cursor.fetchall()
    conn.close()

    return render_template('admin_fees.html',
        fees=fees,
        students=students,
        success=success,
        active='fees',
        an_yi_tace=an_yi_tace,
        ajin_da_aka_zaba=ajin_da_aka_zaba,
        sashen_da_aka_zaba=sashen_da_aka_zaba,
        zangon_da_aka_zaba=zangon_da_aka_zaba,
        nau_in_da_aka_zaba=nau_in_da_aka_zaba,
        zangunan_da_ake_da=zangunan_da_ake_da
    )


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
    return redirect(url_for('admin_fee_schedule'))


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
    return redirect(url_for('admin_fees'))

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
    return redirect(url_for('admin_blog'))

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
    return redirect(url_for('admin_notifications'))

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
# Teacher Dashboard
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



# Teacher Students
@app.route('/teacher/students')
def teacher_students():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    class_filter = request.args.get('class_filter', '')

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    if class_filter:
        cursor.execute(
            "SELECT * FROM users WHERE role = 'student' AND class = %s ORDER BY full_name",
            (class_filter,)
        )
    else:
        cursor.execute("SELECT * FROM users WHERE role = 'student' ORDER BY full_name")

    students = cursor.fetchall()
    conn.close()

    return render_template('teacher_students.html',
        students=students,
        class_filter=class_filter,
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


# Teacher Scores
@app.route('/teacher/scores', methods=['GET', 'POST'])
def teacher_scores():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None
    error = None

    # Read filters for both GET and POST requests.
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

        if total_score >= 75:
            grade = 'A'
        elif total_score >= 65:
            grade = 'B'
        elif total_score >= 55:
            grade = 'C'
        elif total_score >= 45:
            grade = 'D'
        elif total_score >= 35:
            grade = 'E'
        else:
            grade = 'F'

        try:
            cursor.execute(
                """INSERT INTO results
                (student_id, subject, ca1_score, ca2_score, exam_score,
                 total_score, grade, term, session, teacher_comment)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (student_id, subject, ca1_score, ca2_score, exam_score,
                 total_score, grade, term, academic_session, teacher_comment)
            )
            conn.commit()
            success = 'Scores saved successfully!'
        except Exception:
            conn.rollback()
            error = 'Error saving scores. Please try again.'

    # Always execute the student SELECT before calling fetchall(), including on GET.
    sharudda = ["role = 'student'"]
    kimomi = []

    if class_filter:
        sharudda.append("class = %s")
        kimomi.append(class_filter)

    if section_filter:
        sharudda.append("section LIKE %s")
        kimomi.append(f"%{section_filter}%")

    cursor.execute(
        "SELECT id, full_name, class, section FROM users WHERE "
        + " AND ".join(sharudda)
        + " ORDER BY full_name",
        tuple(kimomi)
    )
    students = cursor.fetchall()

    cursor.execute(
        """SELECT results.*, users.full_name
        FROM results
        JOIN users ON results.student_id = users.id
        ORDER BY results.id DESC
        LIMIT 10"""
    )
    recent = cursor.fetchall()
    conn.close()

    return render_template(
        'teacher_scores.html',
        students=students,
        recent=recent,
        success=success,
        error=error,
        class_filter=class_filter,
        section_filter=section_filter,
        name=session['full_name'],
        active='scores'
    )


# Teacher Behaviors
@app.route('/teacher/behaviors', methods=['GET', 'POST'])
def teacher_behaviors():
    if 'user_id' not in session or session['role'] != 'teacher':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        student_id = request.form['student_id']
        house = request.form.get('house', '')
        term = request.form['term']
        academic_session = request.form['session']

        if house:
            cursor.execute("UPDATE users SET house = %s WHERE id = %s", (house, student_id))

        fields = ['punctuality','class_attendance','carrying_out_assignment','neatness','politeness',
                  'relationship_with_staff','attentiveness','initiative','emotional_stability',
                  'attitude_to_study','attitude_to_school','attitude_to_property','club_and_societies',
                  'game_and_sports','manual_skill','handwriting','times_present','times_absent']
        values = [request.form.get(f, 0) for f in fields]
        form_teacher_comment = request.form.get('form_teacher_comment', '')
        house_master_comment = request.form.get('house_master_comment', '')

        cursor.execute("SELECT COUNT(*) as c FROM users WHERE class = (SELECT class FROM users WHERE id = %s)", (student_id,))
        number_in_class = cursor.fetchone()['c']

        cursor.execute(
            f"""INSERT INTO behaviors
            (student_id, term, session, {', '.join(fields)}, number_in_class, form_teacher_comment, house_master_comment)
            VALUES (%s, %s, %s, {', '.join(['%s']*len(fields))}, %s, %s, %s)""",
            [student_id, term, academic_session] + values + [number_in_class, form_teacher_comment, house_master_comment]
        )
        conn.commit()
        success = 'Behavior record saved!'

    cursor.execute("SELECT id, full_name, class FROM users WHERE role = 'student' ORDER BY full_name")
    students = cursor.fetchall()
    conn.close()

    return render_template('teacher_behaviors.html',
        students=students,
        success=success,
        name=session['full_name'],
        active='behaviors'
    )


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
            # Step 2: guardian picked which child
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

            reset_link = f"https://assibyaan-islamic-academy.onrender.com/reset_password/{token}"
            if send_reset_email(user['guardian_email'] or user['email'], reset_link):
                success = f"Reset link sent for {user['full_name']}'s account! Check the email inbox."
            else:
                error = 'Failed to send email. Please try again.'

        else:
            # Step 1: guardian enters email, find matching children OR staff account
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
                # Single match (teacher/admin, or only one child) - send reset directly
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

                reset_link = f"https://assibyaan-islamic-academy.onrender.com/reset_password/{token}"
                if send_reset_email(email, reset_link):
                    success = 'Reset link sent! Check your email inbox.'
                else:
                    error = 'Failed to send email. Please try again.'
            else:
                # Multiple children share this guardian email - let them choose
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

    # Check token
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



# School Settings (Current Term)
@app.route('/admin/settings', methods=['GET', 'POST'])
def admin_settings():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        current_term = request.form['current_term']
        current_session = request.form['current_session']
        cursor.execute(
            "UPDATE school_info SET current_term = %s, current_session = %s WHERE id = 1",
            (current_term, current_session)
        )
        conn.commit()
        success = 'Current term updated!'

    cursor.execute("SELECT * FROM school_info WHERE id = 1")
    info = cursor.fetchone()
    conn.close()

    return render_template('admin_settings.html', info=info, success=success, active='settings')



# Logout route
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
