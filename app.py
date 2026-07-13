import smtplib
import secrets
from config import BREVO_API_KEY
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from config import MAIL_EMAIL, MAIL_PASSWORD
from datetime import datetime, timedelta
from datetime import timedelta, datetime
from flask import Flask, render_template, request, redirect, url_for, session
from database import get_connection
from config import SECRET_KEY, PAYSTACK_SECRET_KEY, PAYSTACK_PUBLIC_KEY
import bcrypt
import requests
import os
app = Flask(__name__, static_folder='static', static_url_path='/static')
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = timedelta(minutes=30)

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
        email = request.form['email']
        password = request.form['password']
        ip = request.remote_addr

        # Check login attempts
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
        cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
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
                error = f'Invalid email or password. {attempts_left} attempt(s) remaining.'
            else:
                error = 'Too many failed attempts. Try again in 5 minutes.'

    return render_template('login.html', error=error)

# Register route
@app.route('/register', methods=['GET', 'POST'])
def register():
    error = None

    # Check how many admins exist
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT COUNT(*) as count FROM users WHERE role = 'admin'")
    admin_count = cursor.fetchone()['count']
    conn.close()

    admin_allowed = admin_count < 2

    if request.method == 'POST':
        full_name = request.form['full_name']
        email = request.form['email']
        password = request.form['password']
        role = request.form['role']

        # Security check - prevent extra admins
        if role == 'admin' and not admin_allowed:
            error = 'Maximum number of admins reached!'
            return render_template('register.html',
                error=error,
                admin_allowed=admin_allowed
            )

        hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())
        try:
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO users (full_name, email, password, role) VALUES (%s, %s, %s, %s)",
                (full_name, email, hashed.decode('utf-8'), role)
            )
            conn.commit()
            conn.close()
            return redirect(url_for('login'))
        except Exception as e:
            error = 'Email already exists!'

    return render_template('register.html',
        error=error,
        admin_allowed=admin_allowed
    )

# Student Dashboard route
@app.route('/dashboard')
def student_dashboard():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    
    user_id = session['user_id']
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    
    # Get student stats
    cursor.execute("SELECT COUNT(*) as count FROM results WHERE student_id = %s", (user_id,))
    total_results = cursor.fetchone()['count']
    cursor.execute("SELECT COUNT(*) as count FROM fees WHERE student_id = %s AND status = 'unpaid'", (user_id,))
    unpaid_fees = cursor.fetchone()['count']
    cursor.execute("SELECT SUM(total_score) as total FROM results WHERE student_id = %s", (user_id,))
    total_score_row = cursor.fetchone()
    total_score = total_score_row['total'] or 0
    
    conn.close()
    
    return render_template('dashboard.html',
        name=session['full_name'],
        role=session['role'],
        total_results=total_results,
        unpaid_fees=unpaid_fees,
        total_score=total_score,
        active='dashboard',
        notifications=get_notifications(user_id)
    )

# Results route
@app.route('/results')
def results():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    term = request.args.get('term', '1st')
    academic_session = request.args.get('session', '2024/2025')
    user_id = session['user_id']

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s",
        (user_id, term, academic_session)
    )
    student_results = cursor.fetchall()

    cursor.execute(
        "SELECT student_id, SUM(total_score) as grand_total FROM results WHERE term = %s AND session = %s GROUP BY student_id ORDER BY grand_total DESC",
        (term, academic_session)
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
    academic_session = request.args.get('session', '2024/2025')
    user_id = session['user_id']

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
    student = cursor.fetchone()

    cursor.execute(
        "SELECT * FROM results WHERE student_id = %s AND term = %s AND session = %s",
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
        "SELECT student_id, SUM(total_score) as grand_total FROM results WHERE term = %s AND session = %s GROUP BY student_id ORDER BY grand_total DESC",
        (term, academic_session)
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

    return render_template('report_card.html',
        student=student,
        results=results,
        info=info,
        term_info=term_info,
        term=term,
        academic_session=academic_session,
        position=position_str,
        average=average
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

# Payment route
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

    balance = fee['amount'] - fee['amount_paid']

    return render_template('payment.html',
        fee=fee,
        balance=balance,
        email=user['email'],
        public_key=PAYSTACK_PUBLIC_KEY,
        role=session['role'],
        name=session['full_name'],
        active='fees'
    )

# Verify Payment route
@app.route('/verify_payment')
def verify_payment():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    reference = request.args.get('reference')
    fee_id = request.args.get('fee_id')
    amount = float(request.args.get('amount'))

    headers = {'Authorization': f'Bearer {PAYSTACK_SECRET_KEY}'}
    response = requests.get(
        f'https://api.paystack.co/transaction/verify/{reference}',
        headers=headers
    )
    data = response.json()

    if data['status'] and data['data']['status'] == 'success':
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM fees WHERE id = %s", (fee_id,))
        fee = cursor.fetchone()
        new_amount_paid = fee['amount_paid'] + amount

        if new_amount_paid >= fee['amount']:
            status = 'paid'
        else:
            status = 'partial'

        cursor.execute(
            "UPDATE fees SET amount_paid = %s, status = %s WHERE id = %s",
            (new_amount_paid, status, fee_id)
        )
        conn.commit()
        conn.close()

    return redirect(url_for('fees'))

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
    conn.close()

    return render_template('admin_dashboard.html',
        total_students=total_students,
        total_results=total_results,
        total_fees=total_fees,
        total_posts=total_posts,
        active='dashboard',
        notifications=get_notifications(session['user_id'])
    )

# Admin Students
@app.route('/admin/students', methods=['GET', 'POST'])
def admin_students():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    error = None
    success = None

    if request.method == 'POST':
        full_name = request.form['full_name']
        email = request.form['email']
        password = request.form['password']
        role = request.form['role']
        student_class = request.form.get('class', 'JSS1')
        hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt())

        passport_filename = 'default.png'
        if 'passport' in request.files:
            file = request.files['passport']
            if file.filename != '':
                passport_filename = f"{email.replace('@','_').replace('.','_')}_{file.filename}"
                file.save(os.path.join('static/uploads', passport_filename))

        try:
            cursor.execute(
                "INSERT INTO users (full_name, email, password, role, passport, class) VALUES (%s, %s, %s, %s, %s, %s)",
                (full_name, email, hashed.decode('utf-8'), role, passport_filename, student_class)
            )
            conn.commit()
            success = f'Student {full_name} added successfully!'
        except Exception as e:
            error = 'Email already exists!'

    cursor.execute("SELECT * FROM users ORDER BY created_at DESC")
    students = cursor.fetchall()
    conn.close()

    return render_template('admin_students.html',
        students=students,
        error=error,
        success=success,
        active='students'
    )

# Delete Student
@app.route('/admin/students/delete/<int:id>')
def delete_student(id):
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return redirect(url_for('admin_students'))

# Admin Results
@app.route('/admin/results', methods=['GET', 'POST'])
def admin_results():
    if 'user_id' not in session or session['role'] != 'admin':
        return redirect(url_for('login'))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    success = None

    if request.method == 'POST':
        student_id = request.form['student_id']
        subject = request.form['subject']
        ca_score = float(request.form['ca_score'])
        test_score = float(request.form['test_score'])
        exam_score = float(request.form['exam_score'])
        total_score = ca_score + test_score + exam_score
        term = request.form['term']
        academic_session = request.form['session']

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

        cursor.execute(
            "INSERT INTO results (student_id, subject, ca_score, test_score, exam_score, total_score, grade, term, session) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (student_id, subject, ca_score, test_score, exam_score, total_score, grade, term, academic_session)
        )
        conn.commit()
        success = 'Result added successfully!'

    cursor.execute("SELECT results.*, users.full_name FROM results JOIN users ON results.student_id = users.id ORDER BY results.id DESC")
    results = cursor.fetchall()
    cursor.execute("SELECT id, full_name FROM users WHERE role = 'student'")
    students = cursor.fetchall()
    conn.close()

    return render_template('admin_results.html',
        results=results,
        students=students,
        success=success,
        active='results'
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

        cursor.execute(
            "INSERT INTO fees (student_id, term, session, amount, amount_paid, status, due_date) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (student_id, term, academic_session, amount, amount_paid, status, due_date)
        )
        conn.commit()
        success = 'Fee record added successfully!'

    cursor.execute("SELECT fees.*, users.full_name FROM fees JOIN users ON fees.student_id = users.id ORDER BY fees.id DESC")
    fees = cursor.fetchall()
    cursor.execute("SELECT id, full_name FROM users WHERE role = 'student'")
    students = cursor.fetchall()
    conn.close()

    return render_template('admin_fees.html',
        fees=fees,
        students=students,
        success=success,
        active='fees'
    )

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
    cursor.execute("SELECT COUNT(*) as count FROM users WHERE role = 'student'")
    total_students = cursor.fetchone()['count']
    cursor.execute("SELECT COUNT(*) as count FROM results")
    total_results = cursor.fetchone()['count']
    conn.close()

    return render_template('teacher_dashboard.html',
        name=session['full_name'],
        teacher=teacher,
        email=user['email'],
        total_students=total_students,
        total_results=total_results,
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
    class_filter = request.args.get('class_filter', '')

    if request.method == 'POST':
        class_filter = request.form.get('class_filter', '')

        # Only process scores if actual score data submitted
        if request.form.get('ca_score', '') != '':
            student_id = request.form['student_id']
            subject = request.form['subject']
            ca_score = float(request.form['ca_score'])
            test_score = float(request.form['test_score'])
            exam_score = float(request.form['exam_score'])
            total_score = ca_score + test_score + exam_score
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
                    "INSERT INTO results (student_id, subject, ca_score, test_score, exam_score, total_score, grade, term, session, teacher_comment) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (student_id, subject, ca_score, test_score, exam_score, total_score, grade, term, academic_session, teacher_comment)
                )
                conn.commit()
                success = 'Scores saved successfully!'
            except Exception as e:
                error = 'Error saving scores. Please try again.'

    if class_filter:
        cursor.execute(
            "SELECT id, full_name, class FROM users WHERE role = 'student' AND class = %s ORDER BY full_name",
            (class_filter,)
        )
    else:
        cursor.execute("SELECT id, full_name, class FROM users WHERE role = 'student' ORDER BY full_name")

    students = cursor.fetchall()
    cursor.execute(
        "SELECT results.*, users.full_name FROM results JOIN users ON results.student_id = users.id ORDER BY results.id DESC LIMIT 10"
    )
    recent = cursor.fetchall()
    conn.close()

    return render_template('teacher_scores.html',
        students=students,
        recent=recent,
        success=success,
        error=error,
        class_filter=class_filter,
        name=session['full_name'],
        active='scores'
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

        cursor.execute(
            "UPDATE users SET full_name = %s WHERE id = %s",
            (full_name, session['user_id'])
        )
        cursor.execute("SELECT id FROM teachers WHERE user_id = %s", (session['user_id'],))
        existing = cursor.fetchone()

        if existing:
            cursor.execute(
                "UPDATE teachers SET phone = %s, subjects = %s, qualification = %s WHERE user_id = %s",
                (phone, subjects, qualification, session['user_id'])
            )
        else:
            cursor.execute(
                "INSERT INTO teachers (user_id, phone, subjects, qualification) VALUES (%s, %s, %s, %s)",
                (session['user_id'], phone, subjects, qualification)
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
            <p style="color: #4a5a7a;">You requested to reset your MySchoolPortal password.</p>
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
                MySchoolPortal — Powered by Jaidatech Ventures
            </p>
        </div>
    </body>
    </html>
    """

    payload = {
        "sender": {"name": "MySchoolPortal", "email": MAIL_EMAIL},
        "to": [{"email": to_email}],
        "subject": "MySchoolPortal - Password Reset Request",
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

    if request.method == 'POST':
        email = request.form['email']

        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
        user = cursor.fetchone()

        if user:
            # Generate token
            token = secrets.token_urlsafe(32)
            expires_at = datetime.now() + timedelta(minutes=30)

            # Save token
            cursor.execute(
                "INSERT INTO password_resets (email, token, expires_at) VALUES (%s, %s, %s)",
                (email, token, expires_at)
            )
            conn.commit()

            # Send email
            reset_link = f"https://myschoolportal-mxa1.onrender.com/reset_password/{token}"
            if send_reset_email(email, reset_link):
                success = 'Reset link sent! Check your email inbox.'
            else:
                error = 'Failed to send email. Please try again.'
        else:
            error = 'Email address not found!'

        conn.close()

    return render_template('forgot_password.html',
        error=error,
        success=success
    )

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

# Logout route
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

if __name__ == '__main__':
    app.run(debug=True)
