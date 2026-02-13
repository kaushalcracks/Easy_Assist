from flask import Flask, render_template, request, redirect, url_for, flash, send_file, session
from flask_bcrypt import Bcrypt
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
import psycopg2
import os
import io
import re
import pandas as pd
from hashlib import md5
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash
from flask_session import Session
from pdf2image import convert_from_bytes
import google.generativeai as genai
from PIL import Image
from fpdf import FPDF

# Load environment variables
load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")
SECRET_KEY = os.getenv("SECRET_KEY", "your_secret_key")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

if not GEMINI_API_KEY:
    raise EnvironmentError("GEMINI_API_KEY environment variable is not set")

genai.configure(api_key=GEMINI_API_KEY)

# Initialize Flask app
app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config['SESSION_TYPE'] = 'filesystem'
app.config['SESSION_FILE_DIR'] = './flask_sessions'
Session(app)

UPLOAD_FOLDER = 'static/uploads'
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
REPORT_FILE = "student_scores.csv"

# Ensure the CSV file is properly initialized
if not os.path.exists(REPORT_FILE):
    df = pd.DataFrame(columns=["Name", "Class & Section", "Roll No", "Score", "Feedback"])
    df.to_csv(REPORT_FILE, index=False)

# Initialize Flask extensions
bcrypt = Bcrypt(app)
login_manager = LoginManager(app)
login_manager.login_view = "register_login"

# Database connection
def get_db_connection():
    try:
        conn = psycopg2.connect(DATABASE_URL, sslmode="require")
        cur = conn.cursor()
        cur.execute("SELECT current_database(), current_user;")
        print("CONNECTED TO:", cur.fetchone())
        cur.close()
        return conn
    except Exception as e:
        print(f"❌ Database connection failed: {e}")
        return None


# User Model
class User(UserMixin):
    def __init__(self, id, name, email, role):
        self.id = id
        self.name = name
        self.email = email
        self.role = role


@login_manager.user_loader
def load_user(user_id):
    # Robust check for None or "None" string to prevent database errors
    if user_id is None or user_id == 'None':
        return None
        
    conn = get_db_connection()
    if conn:
        try:
            user_id_int = int(user_id)
            cursor = conn.cursor()
            cursor.execute("SELECT id, name, email, role FROM users WHERE id = %s", (user_id_int,))
            user = cursor.fetchone()
            conn.close()
            if user:
                return User(id=user[0], name=user[1], email=user[2], role=user[3])
        except (ValueError, TypeError):
            conn.close()
            return None
    return None

# Initialize database
def init_db():
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor()
        cursor.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        email VARCHAR(100) UNIQUE NOT NULL,
        password VARCHAR(255) NOT NULL,
        role VARCHAR(20) NOT NULL
    )
''')

        conn.commit()
        cursor.close()
        conn.close()

@app.route("/", methods=["GET"])
def home():
    # MODIFIED: Redirect directly to the dashboard
    return redirect(url_for("dashboard"))

@app.route("/add_roll_no_column")
def add_roll_no_column():
    conn = get_db_connection()
    if not conn:
        return "Database connection failed."

    cursor = conn.cursor()

    # Add roll_no column only if it doesn't exist
    cursor.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 
                FROM information_schema.columns 
                WHERE table_name='users' AND column_name='roll_no'
            ) THEN
                ALTER TABLE users ADD COLUMN roll_no VARCHAR(20) UNIQUE;
            END IF;
        END$$;
    """)

    conn.commit()
    cursor.close()
    conn.close()
    return "✅ roll_no column added (if not already present)."

@app.route("/create_tables")
def create_tables():
    conn = get_db_connection()
    if not conn:
        return "Database connection failed."

    cursor = conn.cursor()

    # USERS TABLE
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) UNIQUE NOT NULL,
            password VARCHAR(255) NOT NULL,
            role VARCHAR(20) NOT NULL
        );
    """)

    # EVALUATIONS TABLE
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS evaluations (
            id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            class_section VARCHAR(100),
            roll_no VARCHAR(20),
            score VARCHAR(20),
            feedback TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)

    conn.commit()
    cursor.close()
    conn.close()

    return "✅ Tables created successfully."


@app.route("/print_users")
def print_users():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM users;")
    rows = cursor.fetchall()

    cursor.close()
    conn.close()

    output = "<h2>Users Table</h2><pre>"
    for row in rows:
        output += str(row) + "\n"
    output += "</pre>"

    return output

@app.route("/print_evaluations")
def print_evaluations():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM evaluations;")
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return "<pre>" + "\n".join(str(r) for r in rows) + "</pre>"


@app.route("/register", methods=["GET", "POST"])
def register_login():
    if request.method == "POST":
        action = request.form["action"]

        if action == "register":
            name = request.form["name"]
            email = request.form["email"]
            password = request.form["password"]
            role = request.form["role"]
            roll_no = None
            if role == "student":
               roll_no = request.form.get("roll_no")
               if not roll_no:
                  flash("Roll number is required for students!", "danger")
                  return redirect(url_for("register_login"))


            hashed_password = generate_password_hash(password, method="pbkdf2:sha256")

            conn = get_db_connection()
            if conn:
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "INSERT INTO users (name, email, password, role, roll_no) VALUES (%s, %s, %s, %s, %s)",
                        (name, email, hashed_password, role, roll_no)
                    )
                    conn.commit()
                    flash("✅ Registration successful! You can now log in.", "success")
                except Exception as e:
                    print(e)
                    conn.rollback()
                finally:
                    cursor.close()
                    conn.close()

        elif action == "login":
            email = request.form["email"]
            password = request.form["password"]

            conn = get_db_connection()
            if conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, name, email, password, role FROM users WHERE email = %s",
                    (email,)
                )
                user = cursor.fetchone()
                cursor.close()
                conn.close()

                if user and check_password_hash(user[3], password):
                    user_obj = User(
                        id=user[0],
                        name=user[1],
                        email=user[2],
                        role=user[4]
                    )
                    login_user(user_obj)
                    flash("✅ Login successful!", "success")
                    return redirect(url_for("student_dashboard"))
                else:
                    flash("❌ Invalid email or password!", "danger")

    return render_template("register.html")



@app.route("/dashboard")
@login_required
def dashboard():

    if current_user.role == "teacher":
        return redirect(url_for("teacher_dashboard"))

    elif current_user.role == "student":
        return redirect(url_for("student_dashboard"))

    else:
        flash("Invalid role assigned.")
        return redirect(url_for("logout"))


@app.route("/teacher/dashboard", methods=["GET", "POST"])
@login_required
def teacher_dashboard():

    if current_user.role != "teacher":
        flash("Access denied.")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        # Get form data
        name = request.form.get("name")
        class_section = request.form.get("class_section")
        roll_no = request.form.get("roll_no")
        user_score = request.form.get("user_score")
        pdf_file = request.files.get("pdf_file")
        question_pdf = request.files.get("question_pdf")
        model_pdf = request.files.get("model_pdf")

        # Validate
        if not (name and class_section and roll_no and user_score and pdf_file and question_pdf and model_pdf):
            flash("All fields are required!")
            return redirect(url_for("teacher_dashboard"))

        # Save uploaded files
        filename = pdf_file.filename
        save_path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        pdf_file.save(save_path)

        question_path = os.path.join(app.config["UPLOAD_FOLDER"], "question_" + question_pdf.filename)
        model_path = os.path.join(app.config["UPLOAD_FOLDER"], "model_" + model_pdf.filename)
        question_pdf.save(question_path)
        model_pdf.save(model_path)

        try:
            # Convert PDFs to images
            student_images = convert_pdf_to_images(save_path)
            question_images = convert_pdf_to_images(question_path)
            model_images = convert_pdf_to_images(model_path)

            # Evaluate the entire paper using AI
            final_feedback_text = evaluate_entire_paper(student_images, question_images, model_images)

            # Extract score for flash message
            score_match = re.search(r"FINAL SCORE:\s*(\d+)\s*/\s*(\d+)", final_feedback_text, re.IGNORECASE)
            display_score = score_match.group(1).strip() if score_match else "Not found"

            # Find student ID by roll_no
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE roll_no = %s AND role='student'", (roll_no,))
            student = cursor.fetchone()
            cursor.close()
            conn.close()

            if student:
                student_id = student[0]
                save_evaluation_to_db(student_id, class_section, roll_no, display_score, final_feedback_text)
                save_to_file(name, class_section, roll_no, display_score, final_feedback_text)
                flash(f"✅ Evaluation Complete! Final Score: {display_score}")
            else:
                flash("❌ Student with this Roll No not found!", "danger")

        except Exception as e:
            flash(f"❌ Error during evaluation: {str(e)}")

        return render_template("index.html", name=current_user.name, last_roll_no=roll_no)

    # GET request
    return render_template("index.html", name=current_user.name)



@app.route("/student/dashboard", methods=["GET", "POST"])
@login_required
def student_dashboard():
    if current_user.role != "student":
        flash("Access denied.")
        return redirect(url_for("dashboard"))

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT roll_no, score, feedback, created_at
        FROM evaluations
        WHERE student_id = %s
        ORDER BY created_at DESC
    """, (current_user.id,))
    evaluations = cursor.fetchall()
    cursor.close()
    conn.close()

    return render_template("student_dashboard.html", evaluations=evaluations, name=current_user.name)



@app.route("/report")
@login_required
def report():
    return send_file(REPORT_FILE, as_attachment=True)

@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("✅ Logged out successfully!", "success")
    return redirect(url_for("register_login"))

@app.route("/download_feedback/<roll_no>")
@login_required
def download_feedback(roll_no):
    # Read the CSV and find the student by roll number
    if not os.path.exists(REPORT_FILE):
        flash("No feedback available yet.", "danger")
        return redirect(url_for("dashboard"))
    
    df = pd.read_csv(REPORT_FILE)
    student = df[df["Roll No"].astype(str) == str(roll_no)]
    
    if student.empty:
        flash("Student feedback not found.", "danger")
        return redirect(url_for("dashboard"))
    
    student = student.iloc[-1]
    pdf_buffer = generate_feedback_pdf(
        student["Name"],
        student["Class & Section"],
        student["Roll No"],
        student["Score"],
        student["Feedback"].replace(" | ", "\n")  # Convert back to line breaks
    )
    
    return send_file(
        pdf_buffer,
        as_attachment=True,
        download_name=f"Feedback_{student['Roll No']}.pdf",
        mimetype="application/pdf"
    )


# PDF and AI Processing Functions
def convert_pdf_to_images(pdf_path):
    with open(pdf_path, "rb") as f:
        return convert_from_bytes(f.read())

def generate_image_hash(image):
    return md5(convert_image_to_bytes(image)).hexdigest()

def convert_image_to_bytes(image):
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue()

def evaluate_image(image, user_score, question_images, model_images):
    # MODIFIED: Use stable model and detailed prompt, return full text
    model = genai.GenerativeModel(model_name="gemini-2.5-flash")
    
    prompt = f"""
You are an AI teaching assistant evaluating a handwritten student answer.

You are given:
- Question paper pages
- Model answer pages
- Student answer page

MAXIMUM SCORE: {user_score}

INSTRUCTIONS:
- Understand the question from the question paper.
- Compare the student answer ONLY against the model answer.
- Award partial marks where appropriate.
- Do NOT invent answers beyond the model answer.

FORMAT:
SCORE: X/{user_score}

DETAILED FEEDBACK:
- Correct points
- Missing / incorrect points
- Suggestions for improvement
"""


    try:
        response = model.generate_content([prompt, *question_images, *model_images, image])

        if response and hasattr(response, 'text'):
            return response.text # Return the full feedback
        return "Evaluation not available."
    except Exception as e:
        print(f"Error evaluating image: {e}")
        return "Error evaluating image"

def evaluate_entire_paper(student_images, question_images, model_images):
    model = genai.GenerativeModel(model_name="gemini-2.5-flash")

    prompt = """
You are an AI examiner.

The QUESTION PAPER contains:
- Questions
- Marks per question (explicitly mentioned)

The MODEL ANSWER contains:
- Ideal answers per question

The STUDENT ANSWER contains:
- Answers written across pages (may not match question order)

TASK:
1. Extract questions and their marks from the question paper.
2. Match each student answer to the correct question.
3. Compare ONLY with the model answer.
4. Award marks PER QUESTION (strictly follow question paper marks).
5. Give total score.

OUTPUT FORMAT (STRICT):
Q1 (2 marks):
- Awarded: X/2
- Feedback: ...

Q2 (5 marks):
- Awarded: X/5
- Feedback: ...

FINAL SCORE: Y / TOTAL
"""

    response = model.generate_content(
        [prompt, *question_images, *model_images, *student_images]
    )

    return response.text if hasattr(response, "text") else "Evaluation failed"


def save_to_file(name, class_section, roll_no, score, feedback):
    # MODIFIED: Add "Feedback" column and save feedback data
    report_columns = ["Name", "Class & Section", "Roll No", "Score", "Feedback"]
    
    if not os.path.exists(REPORT_FILE):
        df = pd.DataFrame(columns=report_columns)
        df.to_csv(REPORT_FILE, index=False)
    
    df = pd.read_csv(REPORT_FILE)
    new_data = pd.DataFrame([{
        "Name": name, 
        "Class & Section": class_section, 
        "Roll No": roll_no, 
        "Score": score,
        "Feedback": feedback.replace("\n", " | ")
    }])
    df = pd.concat([df, new_data], ignore_index=True)
    df.to_csv(REPORT_FILE, index=False)

def save_evaluation_to_db(student_id, class_section, roll_no, score, feedback):
    conn = get_db_connection()
    if not conn:
        return "DB connection failed"

    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO evaluations (student_id, class_section, roll_no, score, feedback)
        VALUES (%s, %s, %s, %s, %s)
    """, (student_id, class_section, roll_no, score, feedback))
    conn.commit()
    cursor.close()
    conn.close()




def generate_feedback_pdf(name, class_section, roll_no, score, feedback):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Arial", "B", 16)
    pdf.cell(0, 10, "Student Feedback Report", ln=True, align="C")
    
    pdf.set_font("Arial", "", 12)
    pdf.ln(10)
    pdf.cell(0, 10, f"Name: {name}", ln=True)
    pdf.cell(0, 10, f"Class & Section: {class_section}", ln=True)
    pdf.cell(0, 10, f"Roll No: {roll_no}", ln=True)
    pdf.cell(0, 10, f"Score: {score}", ln=True)
    
    pdf.ln(10)
    pdf.multi_cell(0, 8, f"Feedback:\n{feedback}")
    
    # Save PDF to memory buffer
    pdf_bytes = pdf.output(dest='S').encode('latin1')  # <-- fix
    pdf_buffer = io.BytesIO(pdf_bytes)
    pdf_buffer.seek(0)
    return pdf_buffer


if __name__ == "__main__":
    # You might need to run init_db() once if you start with a fresh database
    # init_db() 
    app.run(debug=True)