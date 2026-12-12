# Assibyaan Islamic Academy - School Portal

A school management portal for **Assibyaan Islamic Academy** (Kaduna, Nigeria), built with Flask and MySQL.
Developed by **Jaidatech Ventures**.

## Features

**For the administration**
- Enrol students and staff. Admission numbers are generated automatically (ASI/2026/001).
- Students can attend several sections (Conventional, Islamiyya, Tahfeez), each with its own class.
- Teachers are assigned sections and subjects. They see only their own students.
- Fee schedule per class, section, fee type, term and session. Backfill creates fees for existing students.
- Fees per section, with School Fee and Exam Fee records. Payment through Paystack, with a service-charge split.
- Results release calendar: a term's results are hidden until the admin releases them. Previous terms stay visible.
- Automatic promotion when a session's 3rd Term is released, with Revert and Promote-anyway review.
- Principal's comments, settings, notifications and blog.

**For teachers**
- Add scores (CA1, CA2, Exam) for students in their sections. Totals and grades are calculated.
- Record behaviour and physical abilities for each student.
- View their students, filtered by class and section.

**For students and parents**
- Choose a section, fee type, term and session to see and pay fees.
- Choose a section, term and session to see results and print a report card for that section.
- See teachers for their class and section, profile and passport photo.

## Technology

- Python 3.12, Flask, Jinja2
- MySQL 8 (local for development, Clever Cloud for live)
- Paystack (payments), Brevo (email), Cloudinary (passport photos)
- Hosting: Render (web service)

## Project layout

```
app.py                 all routes and business logic
config.py              reads settings from .env
database.py            database connection
templates/             HTML pages (Jinja2)
static/css/style.css   the look of the portal
static/uploads/        school logo and assets
fill_student_sections.py   one-time fix for older students
migration_*.sql        database changes (run once, in order)
```

## Setting up on your computer

1. Install Python 3.12 and MySQL 8.
2. Create the database and tables (see **Database changes** below).
3. Create a file named `.env` in the project folder (never commit it). Add these names with your own values:
   ```
   DB_HOST=localhost
   DB_USER=root
   DB_PASSWORD=your_password
   DB_NAME=assibyaanportal
   DB_PORT=3306
   SECRET_KEY=a_long_random_text
   PAYSTACK_SECRET_KEY=sk_test_...
   PAYSTACK_PUBLIC_KEY=pk_test_...
   PAYSTACK_SUBACCOUNT=ACCT_...
   MAIL_EMAIL=school_email@example.com
   BREVO_API_KEY=...
   SITE_URL=http://127.0.0.1:5000
   CLOUDINARY_CLOUD_NAME=...
   CLOUDINARY_API_KEY=...
   CLOUDINARY_API_SECRET=...
   ```
4. Install the packages:
   ```
   pip install -r requirements.txt
   ```
5. Run the portal:
   ```
   python app.py
   ```
   Open http://127.0.0.1:5000

## Database changes (run once, in this order)

Run each file on the local database first, then on the cloud database. Do not run a file twice.
Remove the `USE ...;` line before running on the cloud database.

1. Earlier migrations for the release calendar and the student sections.
2. `migration_sashe_a.sql` - adds `section` to `fees` and `results`.
3. `fill_student_sections.py` - gives older students their section rows. Run it with the correct `.env`.

Check which database a run will change: `DB_HOST=localhost` is the laptop; the Clever Cloud host is the live site.

## Deployment (Render)

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`
- Put every value from `.env` into Render's **Environment** settings. Do not commit `.env`.
- Each push to the `master` branch redeploys the site.

## Important rules

- Never commit `.env`, database backups (`*.sql`) or passwords.
- Never delete a fee record that has a payment; the code keeps paid records.
- Run database changes before using the code that needs them.
- Keep `SITE_URL` equal to the live address, so payment and reset links work.

## Troubleshooting

- **Empty section tabs for an old student:** run `fill_student_sections.py`, then check the student's View page.
- **Results hidden:** the admin must release the term in Settings.
- **Payment not updated:** check that the Paystack webhook URL is `<SITE_URL>/paystack_webhook`.
- **Email not received:** check the Brevo API key and the sender email in Brevo.

## Credits

Built by Jaidatech Ventures for Assibyaan Islamic Academy.
