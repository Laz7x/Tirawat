import email
from flask import Flask, jsonify, render_template, request, redirect, session, abort, flash, url_for
from functools import wraps
# 🛑 แก้ไข: ใช้ชื่อเดิม get_connection ตามการนำเข้าด้านบน
from config import get_connection_sql_auth as get_connection
import hashlib
from werkzeug.utils import secure_filename
import os
import uuid
from datetime import datetime
from functools import wraps
from flask import session, flash, redirect, url_for, g
from werkzeug.security import generate_password_hash, check_password_hash
from collections import defaultdict
app = Flask(__name__)
app.secret_key = os.environ.get('APP_SECRET', 'secretkey123')

# file upload config
ALLOWED_EXTENSIONS = {
    'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tiff', 'tif',
    'webp', 'heic', 'heif'
}
UPLOAD_FOLDER = 'static/uploads'
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# ----------------- helpers / decorators -----------------
def hash_password(password):
    # ** ควรเปลี่ยนไปใช้ generate_password_hash จาก werkzeug.security **
    # นี่คือโค้ดเดิมของคุณ:
    return hashlib.sha256(password.encode('utf-8')).hexdigest()

def is_admin():
    return session.get('role') == 3

def row_to_dict(cursor, row):
    if not row:
        return None
    return {desc[0]: row[idx] for idx, desc in enumerate(cursor.description)}

def rows_to_dicts(cursor, rows):
    """Converts SQL rows and cursor description into a list of dictionaries."""
    if not rows:
        return []
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in rows]

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# --- Decorators ที่แก้ไขชื่อและใช้ url_for ---
# ----------------- History Helper Function (NEW/MODIFIED) -----------------

def get_detailed_history_data(user_id, role, conn):
    """
    ดึงและจัดกลุ่มประวัติการดำเนินการทั้งหมด (ยืม, คืน, เสีย, บิล) ตามวันที่ 
    เพื่อใช้ในหน้า Timeline
    """
    cursor = conn.cursor()
    
    # กำหนด Filter ตาม Role
    user_filter = f"WHERE T.RequesterID = {user_id}"
    if role == 3: # Admin/Manager เห็นทั้งหมด
        user_filter = ""
    
    # 🛑 NOTE: ใช้ UNION ALL เพื่อรวมทุกประเภทของประวัติเข้าด้วยกัน 
    # ต้องมั่นใจว่าทุก SELECT มีจำนวนคอลัมน์ที่เท่ากัน
    
    # 💡 รวบรวมคำสั่ง SQL เพื่อดึงข้อมูลประวัติทั้งหมด (รวมยืม, คืน, เสีย, บิล)
    all_history_query = f"""
    -- 1. Borrow Requests
    SELECT
        BR.BorrowRequestID AS ID, 'borrow' AS Type, BR.RequestNumber AS Num, 
        U.FullName AS RequesterName, U.EmployeeCode, BR.Status, BR.CreatedAt AS ActionDate,
        BR.BorrowDate, BR.ReturnDate AS DueReturnDate, BR.BorrowType,
        D.DeviceName, D.DeviceID, D.AssetNo,
        NULL AS Description, NULL AS Severity, NULL AS ActualReturnDate, NULL AS Amount
    FROM BorrowRequests BR
    JOIN Users U ON BR.RequesterID = U.UserID
    LEFT JOIN BorrowRequestItems BRI ON BR.BorrowRequestID = BRI.BorrowRequestID 
    LEFT JOIN Devices D ON BRI.DeviceID = D.DeviceID
    WHERE BR.RequesterID = {user_id} OR {role} = 3
    
    UNION ALL
    
    -- 2. Return Requests
    SELECT
        RR.ReturnRequestID AS ID, 'return' AS Type, RR.ReturnNumber AS Num, 
        U.FullName AS RequesterName, U.EmployeeCode, RR.Status, RR.CreatedAt AS ActionDate,
        NULL AS BorrowDate, NULL AS DueReturnDate, RR.ReturnType AS BorrowType,
        D.DeviceName, D.DeviceID, D.AssetNo,
        NULL AS Description, NULL AS Severity, RR.ReturnDate AS ActualReturnDate, NULL AS Amount
    FROM ReturnRequests RR
    JOIN Users U ON RR.RequesterID = U.UserID
    LEFT JOIN ReturnItems RI ON RR.ReturnRequestID = RI.ReturnRequestID
    LEFT JOIN BorrowHistory BH ON RI.BorrowHistoryID = BH.HistoryI
    LEFT JOIN Devices D ON BH.DeviceID = D.DeviceID
    WHERE RR.RequesterID = {user_id} OR {role} = 3

    UNION ALL
    
    -- 3. Damage Reports 
    SELECT
        DR.DamageID AS ID, 'damage' AS Type, CAST(DR.DamageID AS VARCHAR) AS Num, 
        U.FullName AS RequesterName, U.EmployeeCode, DR.Status, DR.ReportDate AS ActionDate,
        NULL AS BorrowDate, NULL AS DueReturnDate, NULL AS BorrowType,
        D.DeviceName, D.DeviceID, D.AssetNo,
        DR.Description, DR.Severity, NULL AS ActualReturnDate, NULL AS Amount
    FROM DamageReports DR
    JOIN Users U ON DR.ReportedBy = U.UserID
    LEFT JOIN Devices D ON DR.DeviceID = D.DeviceID
    WHERE DR.ReportedBy = {user_id} OR {role} = 3

    UNION ALL
    
    -- 4. Bills 
    SELECT
        B.BillID AS ID, 'bill' AS Type, CAST(B.BillID AS VARCHAR) AS Num, 
        U.FullName AS RequesterName, U.EmployeeCode, B.Status, B.IssuedDate AS ActionDate,
        NULL AS BorrowDate, NULL AS DueReturnDate, NULL AS BorrowType,
        D.DeviceName, D.DeviceID, D.AssetNo,
        NULL AS Description, NULL AS Severity, NULL AS ActualReturnDate, B.Amount
    FROM DamageBills B
    LEFT JOIN DamageReports DR ON B.DamageReportID = DR.DamageID
    JOIN Users U ON DR.ReportedBy = U.UserID
    LEFT JOIN Devices D ON DR.DeviceID = D.DeviceID
    WHERE DR.ReportedBy = {user_id} OR {role} = 3
    
    ORDER BY ActionDate DESC
    """
    
    cursor.execute(all_history_query)
    all_history = rows_to_dicts(cursor, cursor.fetchall())

    # --- Grouping Logic (for Timeline) ---
    history_by_date = defaultdict(lambda: defaultdict(list))
    
    for record in all_history:
        group_date = 'Unknown Date'
        if record.get('ActionDate'):
            try:
                # แปลงให้เป็น YYYY-MM-DD
                if isinstance(record['ActionDate'], datetime):
                    dt = record['ActionDate']
                else: 
                    dt = datetime.strptime(str(record['ActionDate']).split()[0], '%Y-%m-%d')
                
                group_date = dt.strftime('%Y-%m-%d')
            except Exception:
                pass 

        record['GroupingDate'] = group_date
        record_type = record['Type']
        history_by_date[group_date][record_type].append(record)
        
    # เรียงลำดับวันที่จากใหม่ไปเก่า
    sorted_dates = sorted([d for d in history_by_date.keys() if d != 'Unknown Date'], reverse=True)
    if 'Unknown Date' in history_by_date:
         sorted_dates.append('Unknown Date')

    # สร้าง Final Structure
    final_history_structure = []
    for date in sorted_dates:
        sorted_types = {}
        for type_key, records in history_by_date[date].items():
            records.sort(key=lambda x: x.get('ActionDate', '0'), reverse=True)
            sorted_types[type_key] = records

        final_history_structure.append({
            'date': date,
            'records': sorted_types
        })
        
    return final_history_structure

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'full_name' not in session: # ใช้ 'full_name' ตาม login route
            flash("❌ กรุณาเข้าสู่ระบบก่อน", "danger")
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'full_name' not in session:
            flash("❌ กรุณาเข้าสู่ระบบก่อน", "danger")
            return redirect(url_for('login_page'))
        if not is_admin():
            flash("❌ ไม่มีสิทธิ์เข้าถึงหน้านี้", "danger")
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

def role_required(min_role):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user_role = session.get('role', 0)
            
            if not user_role or user_role < min_role:
                flash("❌ ไม่มีสิทธิ์เข้าถึงหน้านี้ (ต้องการ Role Level " + str(min_role) + " ขึ้นไป)", "danger")
                return redirect(url_for('history')) # Redirect ไปหน้าประวัติแทน
                
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ----------------- routes -----------------
@app.route('/')
def login_page():
    return render_template('login.html')

@app.route('/login', methods=['POST'])
def do_login():
    # 🎯 แก้ไข: รับค่าจาก 'employeecode'
    employeecode = request.form.get('employeecode', '').strip()
    password_input = request.form.get('password', '') 
    
    # 🎯 เปลี่ยนข้อความแจ้งเตือน
    if not employeecode or not password_input:
        flash("❌ โปรดกรอกรหัสพนักงานและรหัสผ่าน", "danger")
        return redirect('/')
        
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        # 🎯 แก้ไข SQL Query: เปลี่ยน WHERE FullName=? เป็น WHERE EmployeeCode=?
        cursor.execute("""
            SELECT RoleID, UserID, FullName, PasswordHash 
            FROM Users 
            WHERE EmployeeCode=? 
        """, (employeecode,)) # 🎯 ใช้ employeecode
        
        user_row = cursor.fetchone()
        user = row_to_dict(cursor, user_row)
        
        if user:
            db_hashed_password = user.get('PasswordHash')
            
            # 🛑 ใช้ check_password_hash เพื่อตรวจสอบรหัสผ่าน
            if db_hashed_password and check_password_hash(db_hashed_password, password_input):
                # รหัสผ่านถูกต้อง
                session['full_name'] = user['FullName']
                session['role'] = int(user['RoleID'])
                session['user_id'] = int(user['UserID'])
                
                flash(f"✅ ยินดีต้อนรับ **{user['FullName']}**", "success")
                return redirect('/dashboard')
            else:
                # รหัสผ่านไม่ถูกต้อง
                flash("❌ รหัสพนักงานหรือรหัสผ่านไม่ถูกต้อง", "danger")
                return redirect('/')
        else:
            # ไม่พบผู้ใช้
            flash("❌ รหัสพนักงานหรือรหัสผ่านไม่ถูกต้อง", "danger")
            return redirect('/')
            
    except Exception as e:
        print(f"❌ Error during login process: {e}")
        flash("❌ เกิดข้อผิดพลาดในการเข้าสู่ระบบ", "danger")
        return redirect('/')
    finally:
        if conn:
            conn.close()

@app.route('/logout')
@login_required
def logout():
    session.clear()
    flash("✅ ออกจากระบบเรียบร้อยแล้ว", "success")
    return redirect('/')

# แก้ไขฟังก์ชัน register (GET) เพื่อดึงข้อมูลแผนกและตำแหน่ง
@app.route('/register', methods=['GET', 'POST'])
@admin_required
def register():
    if request.method == 'POST':
        # รับข้อมูลแบบ JSON (เพราะใน JS เราใช้ fetch แบบ JSON)
        data = request.get_json()
        fullname = data.get('fullname')
        password = data.get('password')
        role_str = data.get('role')
        email = data.get('email')
        phone = data.get('phone')
        department = data.get('department')
        position = data.get('position')
        employeecode = data.get('employeecode')
        
        if not all([fullname, password, role_str, email, employeecode]):
            return jsonify({"ok": False, "message": "❌ โปรดกรอกข้อมูลสำคัญให้ครบถ้วน"}), 400

        hashed_password = generate_password_hash(password) 
        role_id = int(role_str)
            
        conn = get_connection()
        cursor = conn.cursor()
        
        try:
            # ตรวจสอบซ้ำ
            cursor.execute("SELECT UserID FROM Users WHERE FullName=? OR EmployeeCode=?", (fullname, employeecode))
            if cursor.fetchone():
                return jsonify({"ok": False, "message": "❌ ชื่อพนักงานหรือรหัสพนักงานนี้มีอยู่แล้วในระบบ"}), 400
                
            cursor.execute("""
                INSERT INTO Users 
                (FullName, PasswordHash, RoleID, Email, Phone, Department, Position, EmployeeCode, IsActive, CreatedAt)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, GETDATE())
            """, (fullname, hashed_password, role_id, email, phone, department, position, employeecode))
            
            conn.commit()
            return jsonify({"ok": True, "message": f"✅ เพิ่มพนักงานใหม่ {fullname} เรียบร้อยแล้ว"})
            
        except Exception as e:
            conn.rollback()
            return jsonify({"ok": False, "message": f"❌ ล้มเหลว: {str(e)}"}), 500
        finally:
            conn.close()

    # กรณี GET: ส่งรายชื่อแผนกไปที่หน้า HTML (ใช้ API เดิมที่เรามีหรือดึงใหม่)
    return render_template('register.html') # หรือชื่อไฟล์ที่คุณใช้

@app.route('/profile')
@login_required
def profile():
    user_id = session['user_id']
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT UserID, EmployeeCode, FullName, RoleID, Email, Phone, IsActive, CreatedAt, UpdatedAt, Department, Position
        FROM Users
        WHERE UserID=?
    """, (user_id,))
    user = row_to_dict(cursor, cursor.fetchone())
    conn.close()
    role_map = {1: 'User', 2: 'HR', 3: 'Admin'}
    role_name = role_map.get(user['RoleID'], 'Unknown') if user else 'Unknown'
    return render_template('profile.html', user=user, role_name=role_name)

# ------------------- Dashboard -------------------
@app.route('/dashboard')
@login_required
def dashboard():
    user = session.get('full_name')
    role = session.get('role')
    user_id = session.get('user_id')
    
    conn = get_connection()
    cursor = conn.cursor()
    
    is_admin = (role == 3)
    user_filter_bh = f" AND bh.UserID = {user_id}" if not is_admin else ""
    user_filter_req = f" AND RequesterID = {user_id}" if not is_admin else ""

    asset_types = []  # Initialize asset_types
    try:
        # **A. ดึงข้อมูลอุปกรณ์หลัก (สำหรับตาราง Devices)**
        cursor.execute("""
            SELECT DeviceID, Category, DeviceName, Brand, AssetNo, SerialNumber, Quantity, Notes, DeviceImage, Status ,AssetSubType
            FROM Devices
        """)
        devices = rows_to_dicts(cursor, cursor.fetchall())
        device_list = []
        for d in devices:
            device_list.append({
                "DeviceID": d.get("DeviceID"),
                "DeviceType": d.get("Category"),
                "ModelName": d.get("DeviceName"),
                "Brand": d.get("Brand"),
                "AssetNo": d.get("AssetNo"),
                "SerialNumber": d.get("SerialNumber"),
                "Quantity": d.get("Quantity"),
                "ItemNote": d.get("Notes"),
                "DeviceImage": d.get("DeviceImage"),
                "Status": d.get("Status"),
                "AssetSubType": d.get("AssetSubType")
            })
            
        # 🟢 NEW: ดึงรายการประเภทอุปกรณ์ที่ไม่ซ้ำกัน (Asset Types)
        cursor.execute("SELECT DISTINCT Category FROM Devices WHERE Category IS NOT NULL AND Category != '' ORDER BY Category")
        # ดึงผลลัพธ์ออกมาเป็น List ของ String
        asset_types = [row[0] for row in cursor.fetchall()]

        # **B. การนับค่าใน Card Summary (ใช้ BorrowHistory และ Requests)**
        pending_borrow_query = f"SELECT COUNT(*) FROM BorrowRequests WHERE Status='pending' {user_filter_req}"
        cursor.execute(pending_borrow_query)
        pending_borrow = cursor.fetchone()[0] or 0
        
        pending_return_query = f"SELECT COUNT(*) FROM ReturnRequests WHERE Status='pending' {user_filter_req}"
        cursor.execute(pending_return_query)
        pending_return = cursor.fetchone()[0] or 0
        
        borrowed_query = f"""
            SELECT ISNULL(SUM(bh.Quantity), 0)
            FROM BorrowHistory bh 
            WHERE bh.Status = 'borrowed' {user_filter_bh}
        """
        cursor.execute(borrowed_query)
        borrowed_items = cursor.fetchone()[0] or 0
        
        cursor.execute("SELECT ISNULL(SUM(Quantity),0) FROM Devices")
        total_items = cursor.fetchone()[0] or 0
        cursor.execute("SELECT ISNULL(SUM(Quantity),0) FROM Devices WHERE LOWER(Status)='available'")
        available_items = cursor.fetchone()[0] or 0
        
        cursor.execute("""
            SELECT ISNULL(SUM(Quantity),0) FROM Devices
            WHERE LOWER(Status) IN ('maintenance','repair','repairing','under_repair')
        """)
        maintenance_items = cursor.fetchone()[0] or 0
        cursor.execute("SELECT COUNT(*) FROM Devices")
        total_models = cursor.fetchone()[0] or 0
        
    except Exception as e:
        print("❌ Error loading dashboard:", e)
        device_list = []
        pending_borrow = 0
        pending_return = 0
        total_items = available_items = borrowed_items = maintenance_items = total_models = 0
    finally:
        conn.close()
        
    return render_template(
        'dashboard.html',
        user=user,
        role=role,
        devices=device_list,
        pending_borrow=pending_borrow,
        pending_return=pending_return,
        total_items=total_items,
        available_items=available_items,
        borrowed_items=borrowed_items,
        maintenance_items=maintenance_items,
        total_models=total_models,
        asset_types=asset_types,  # ⬅️ NEW: ส่ง asset_types ไปยัง Template
        session=session
    )
# ----------------- History & Activity Feed Logic (Fixed 100%) -----------------
@app.route('/history')
@login_required
def history():
    user_id = session.get('user_id')
    role = session.get('role')
    conn = get_connection()
    cursor = conn.cursor()

    query = """
    SELECT * FROM (
        -- 1. คำขอยืม
        SELECT 
            BR.RequestDate as LogTime, 'borrow' as ActionType, U.FullName as Actor, 
            U.UserID as ActorID, -- 🟢 เพิ่ม UserID ของผู้ดำเนินการ
            N'ยื่นคำขอยืมเลขที่ ' + BR.RequestNumber as Details,
            BR.Status, 'primary' as Color, 'fas fa-file-export' as Icon, 
            CAST(BR.BorrowRequestID AS NVARCHAR) as ID
        FROM BorrowRequests BR
        JOIN Users U ON BR.RequesterID = U.UserID
        WHERE (BR.RequesterID = ? OR ? = 3)

        UNION ALL

        -- 2. คำขอคืน
        SELECT 
            RR.CreatedAt as LogTime, 'return' as ActionType, U.FullName as Actor, 
            U.UserID as ActorID, -- 🟢 เพิ่ม UserID
            N'ยื่นคำขอคืนเลขที่ ' + RR.ReturnNumber as Details,
            RR.Status, 'info' as Color, 'fas fa-file-import' as Icon, 
            CAST(RR.ReturnRequestID AS NVARCHAR) as ID
        FROM ReturnRequests RR
        JOIN Users U ON RR.RequesterID = U.UserID
        WHERE (RR.RequesterID = ? OR ? = 3)

        UNION ALL

        -- 3. คลังสินค้า
        SELECT 
            IH.ChangedAt as LogTime, 'inventory' as ActionType, 
            ISNULL(U.FullName, N'Admin') as Actor, 
            U.UserID as ActorID, -- 🟢 เพิ่ม UserID
            N'จัดการคลัง: ' + IH.ChangeType + N' อุปกรณ์: ' + ISNULL(D.DeviceName, N'-') as Details,
            'updated' as Status, 'warning' as Color, 'fas fa-boxes' as Icon, 
            CAST(IH.DeviceID AS NVARCHAR) as ID
        FROM InventoryHistory IH
        LEFT JOIN Devices D ON IH.DeviceID = D.DeviceID
        LEFT JOIN Users U ON IH.ChangedBy = U.UserID
        WHERE (? = 3)

        UNION ALL

        -- 4. พนักงาน
        SELECT 
            CreatedAt as LogTime, 'user' as ActionType, N'System' as Actor, 
            UserID as ActorID, -- 🟢 เพิ่ม UserID
            N'เพิ่มพนักงานใหม่: ' + FullName as Details,
            'active' as Status, 'dark' as Color, 'fas fa-user-plus' as Icon, 
            CAST(UserID AS NVARCHAR) as ID
        FROM Users
        WHERE (? = 3)
    ) AS ActivityLog
    WHERE LogTime IS NOT NULL
    ORDER BY LogTime DESC
    """

    try:
        params = (user_id, role, user_id, role, role, role)
        cursor.execute(query, params)
        raw_logs = rows_to_dicts(cursor, cursor.fetchall())
        
        for l in raw_logs:
            if l.get('LogTime'):
                if isinstance(l['LogTime'], datetime):
                    l['LogTime'] = l['LogTime'].strftime('%d/%m/%Y %H:%M')
                else:
                    l['LogTime'] = str(l['LogTime'])[:16]
            else:
                l['LogTime'] = '-'
            
        return render_template('history.html', logs=raw_logs, role=role)
    except Exception as e:
        print(f"❌ SQL Error: {e}")
        return render_template('history.html', logs=[], role=role)
    finally:
        if conn: conn.close()
# ----------------- Log Injection Functions -----------------

@app.route('/admin/add_device', methods=['POST'])
@admin_required
def add_device():
    """
    ฟังก์ชันเพิ่มอุปกรณ์ที่รวมทุกฟิลด์ (S/N, AssetNo, รูปภาพ) 
    และบันทึกประวัติกิจกรรมลงหน้า Activity Log โดยอัตโนมัติ
    """
    conn = None
    try:
        # 1. รับค่าจากฟอร์ม (รวบรวมทุกฟิลด์จากทั้งสองเวอร์ชัน)
        device_type = request.form.get('DeviceType')
        model_name = request.form.get('ModelName')
        brand = request.form.get('Brand')
        assetno = request.form.get('AssetNo')
        serial = request.form.get('SerialNumber')
        quantity = int(request.form.get('Quantity', 0))
        item_note = request.form.get('ItemNote')
        asset_subtype = request.form.get('AssetSubType') 

        # 2. จัดการไฟล์รูปภาพ
        image = request.files.get('DeviceImage')
        filename = None
        if image and allowed_file(image.filename):
            ext = image.filename.rsplit('.', 1)[1].lower()
            filename = f"{uuid.uuid4().hex}.{ext}"
            upload_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            os.makedirs(os.path.dirname(upload_path), exist_ok=True)
            image.save(upload_path)

        conn = get_connection()
        cursor = conn.cursor()

        # 3. เพิ่มอุปกรณ์ลงตาราง Devices และดึง ID ที่สร้างขึ้นมา (ใช้ OUTPUT INSERTED)
        # เพิ่มคอลัมน์ให้ครบถ้วนตามความต้องการใช้งาน
        cursor.execute("""
            INSERT INTO Devices 
            (DeviceName, Category, AssetSubType, Brand, AssetNo, SerialNumber, Quantity, Status, Notes, DeviceImage, CreatedAt)
            OUTPUT INSERTED.DeviceID
            VALUES (?, ?, ?, ?, ?, ?, ?, 'available', ?, ?, GETDATE())
        """, (model_name, device_type, asset_subtype, brand, assetno, serial, quantity, item_note, filename))
        
        # ดึง ID ของอุปกรณ์ที่เพิ่งสร้างเพื่อนำไปทำ Log
        new_device_id = cursor.fetchone()[0]

        # 4. 🟢 ส่วนแจ้งเตือน: บันทึกลง InventoryHistory เพื่อให้แสดงในหน้าประวัติ (Activity Log)
        # ใช้ข้อมูล ID อุปกรณ์, ผู้ทำรายการ (Admin ID), และรายละเอียดกิจกรรม
        cursor.execute("""
            INSERT INTO InventoryHistory (DeviceID, ChangeType, ChangedBy, ChangedAt, Note, QuantityChange)
            VALUES (?, 'ADD_DEVICE', ?, GETDATE(), ?, ?)
        """, (new_device_id, session.get('user_id'), f"เพิ่มอุปกรณ์ใหม่: {model_name} (S/N: {serial if serial else '-'})", quantity))

        conn.commit()
        flash(f"✅ เพิ่มอุปกรณ์ {model_name} และสร้างบันทึกแจ้งเตือนประวัติเรียบร้อย", "success")

    except Exception as e:
        if conn: conn.rollback()
        print(f"❌ Error adding device: {e}")
        flash(f"❌ ล้มเหลวในการเพิ่มอุปกรณ์: {e}", "danger")
    finally:
        if conn:
            try: conn.close()
            except: pass
    
    return redirect(url_for('admin_devices'))

# ----------------- Delete Logic -----------------

@app.route('/history/delete/<string:record_type>', methods=['POST'])
@login_required
@role_required(2)
def delete_history_all(record_type):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        if record_type == 'all':
            cursor.execute("DELETE FROM InventoryHistory")
            # หมายเหตุ: การลบข้อมูลหลักอื่นอาจต้องระวัง FK
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('history'))

@app.route('/history/delete_selected/<string:record_type>', methods=['POST'])
@login_required
@role_required(2)
def delete_selected_history(record_type):
    data = request.get_json()
    ids = data.get('ids', [])
    if not ids: return jsonify({'error': 'No IDs'}), 400
    
    table_map = {
        'borrow': ('BorrowHistory', 'BorrowRequestID'),
        'return': ('ReturnHistory', 'ReturnRequestID'),
        'damage': ('DamageReports', 'DamageID'),
        'inventory': ('InventoryHistory', 'HistoryID'),
        'user': ('Users', 'UserID')
    }
    
    if record_type not in table_map: return jsonify({'error': 'Invalid Type'}), 400
    
    table, field = table_map[record_type]
    conn = get_connection()
    cursor = conn.cursor()
    try:
        placeholders = ', '.join(['?'] * len(ids))
        cursor.execute(f"DELETE FROM {table} WHERE {field} IN ({placeholders})", tuple(ids))
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        conn.close()

# ----------------- API for Device Details (Admin/User) -----------------
@app.route('/api/device/<int:device_id>', methods=['GET'])
@login_required
def get_device_detail(device_id):
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        # 1. ดึงข้อมูลอุปกรณ์หลัก
        cursor.execute("""
            SELECT 
                DeviceID, Category, AssetSubType, DeviceName, Brand, 
                AssetNo, SerialNumber, Notes, DeviceImage, Status, Quantity
            FROM Devices 
            WHERE DeviceID = ?
        """, (device_id,)) # 🟢 MODIFIED: เพิ่ม AssetSubType ใน SELECT
        row = cursor.fetchone()
        
        if not row:
            conn.close()
            return jsonify({"error": "ไม่พบอุปกรณ์"}), 404

        # ใช้ dict(zip(...)) เพื่อแปลงผลลัพธ์เป็น Dictionary (d)
        d = dict(zip([col[0] for col in cursor.description], row))

        # 2. ดึงข้อมูลผู้ยืมปัจจุบัน (Current Borrower) (โค้ดเดิม)
        cursor.execute("""
            SELECT TOP 1
                BH.UserID, 
                U.FullName, 
                BH.BorrowDate, 
                BH.DueDate AS ReturnDate
            FROM BorrowHistory BH
            JOIN Users U ON BH.UserID = U.UserID
            WHERE 
                BH.DeviceID = ? AND
                BH.Status = 'borrowed'
            ORDER BY BH.BorrowDate DESC
        """, (device_id,))
        borrower_row = cursor.fetchone()
        
        current_borrower = None
        if borrower_row:
            current_borrower = {
                "UserID": borrower_row[0],
                "FullName": borrower_row[1],
                "BorrowDate": str(borrower_row[2]) if borrower_row[2] else None,
                "ReturnDate": str(borrower_row[3]) if borrower_row[3] else None
            }

        conn.close()
        
        # 3. สร้าง Response
        return jsonify({
            "DeviceID": d.get("DeviceID"),
            "Category": d.get("Category"),
            "AssetSubType": d.get("AssetSubType"),  # 🟢 NEW: เพิ่ม AssetSubType
            "DeviceName": d.get("DeviceName"),
            "Brand": d.get("Brand"),
            "AssetNo": d.get("AssetNo"),
            "SerialNumber": d.get("SerialNumber"),
            "Notes": d.get("Notes"), 
            "DeviceImage": d.get("DeviceImage"),
            "Status": d.get("Status"),
            "Quantity": d.get("Quantity"),
            "CurrentBorrower": current_borrower 
        })

    except Exception as e:
        print(f"Error fetching device detail (Device ID: {device_id}): {e}")
        if conn: conn.close()
        return jsonify({'error': 'Internal server error'}), 500

# ----------------- API for Devices Summary -----------------
@app.route('/api/devices_summary')
@login_required
def devices_summary():
    type_ = request.args.get('type')
    user_id = session.get('user_id')
    role = session.get('role')

    conn = get_connection()
    cursor = conn.cursor()

    try:
        query = ""
        if type_ in ['เครื่องทั้งหมด', 'พร้อมยืม']:
            if type_ == 'เครื่องทั้งหมด':
                query = "SELECT DeviceID, DeviceName, Brand, AssetNo, SerialNumber, Category, Quantity, Status, DeviceImage, AssetSubType FROM Devices"
            elif type_ == 'พร้อมยืม':
                query = "SELECT DeviceID, DeviceName, Brand, AssetNo, SerialNumber, Category, Quantity, Status, DeviceImage, AssetSubType FROM Devices WHERE Status = 'available'"
                
        elif type_ == 'อยู่ระหว่างยืม':
            if role != 3: 
                query = f"""
                    SELECT 
                        D.DeviceID, D.DeviceName, D.Brand, D.AssetNo, D.SerialNumber, D.Category, D.Quantity, D.Status, D.DeviceImage, D.AssetSubType,
                        BH.UserID, U.FullName AS UserName, BH.BorrowDate, BH.DueDate
                    FROM Devices D
                    JOIN BorrowHistory BH ON D.DeviceID = BH.DeviceID
                    LEFT JOIN Users U ON BH.UserID = U.UserID
                    WHERE 
                        D.Status = 'borrowed' AND BH.Status = 'borrowed' AND BH.UserID = {user_id}
                        AND BH.HistoryID = (SELECT TOP 1 HistoryID FROM BorrowHistory WHERE DeviceID = D.DeviceID AND Status = 'borrowed' ORDER BY BorrowDate DESC)
                    ORDER BY BH.BorrowDate DESC
                """
            else: 
                query = f"""
                    SELECT 
                        D.DeviceID, D.DeviceName, D.Brand, D.AssetNo, D.SerialNumber, D.Category, D.Quantity, D.Status, D.DeviceImage, D.AssetSubType,  
                        BH.UserID, U.FullName AS UserName, BH.BorrowDate, BH.DueDate
                    FROM Devices D
                    JOIN BorrowHistory BH ON D.DeviceID = BH.DeviceID
                    LEFT JOIN Users U ON BH.UserID = U.UserID
                    WHERE D.Status = 'borrowed' AND BH.Status = 'borrowed'
                    AND BH.HistoryID = (SELECT TOP 1 HistoryID FROM BorrowHistory WHERE DeviceID = D.DeviceID AND Status = 'borrowed' ORDER BY BorrowDate DESC)
                    ORDER BY BH.BorrowDate DESC
                """
                
        elif type_ == 'รออนุมัติยืม' or type_ == 'รออนุมัติคืน':
            return jsonify({'items': []})
        else:
            return jsonify({'items': []})

        cursor.execute(query)
        rows = cursor.fetchall()
        col_names = [desc[0] for desc in cursor.description]

        items = []
        for row in rows:
            item = dict(zip(col_names, row))
            img = item.get("DeviceImage") or ""
            # ลบส่วนเกินของ path ที่ไม่จำเป็น (ถ้ามี)
            img = img.replace("uploads/", "").replace("static/", "").replace("static\\", "")
            item["DeviceImage"] = img
            
            if type_ == 'อยู่ระหว่างยืม' and 'UserID' in item:
                item["CurrentBorrower"] = {
                     "UserID": item.pop("UserID", None),
                     "FullName": item.pop("UserName", None),
                     "BorrowDate": str(item.pop("BorrowDate", "-")),
                     "ReturnDate": str(item.pop("DueDate", "-"))
                 }
            
            items.append(item)

    finally:
        conn.close()

    return jsonify({'items': items})

# ----------------- API for Request Details -----------------
@app.route('/api/request/<int:request_id>', methods=['GET'])
@login_required
def get_request_detail(request_id):
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        r = None 

        # 1. ตรวจสอบ BorrowRequests
        cursor.execute("""
            SELECT 
                BorrowRequestID, RequestNumber, Status, 
                BorrowType, EmployeeCode, 
                BorrowDate, ReturnDate, 
                Note, RequesterID 
            FROM BorrowRequests 
            WHERE BorrowRequestID = ?
        """, (request_id,))
        request_data = cursor.fetchone()

        if request_data:
            r = dict(zip([col[0] for col in cursor.description], request_data))
            r['doc_type'] = 'borrow'
            
            # 🛑 FIX: ดึง DeviceImage, AssetNo, SerialNumber จากตาราง Devices
            cursor.execute("""
                SELECT 
                    BD.DeviceID, D.DeviceName, D.Brand, D.AssetNo, D.SerialNumber, D.Category, D.DeviceImage, D.AssetSubType, BD.Quantity 
                FROM BorrowRequestItems BD 
                LEFT JOIN Devices D ON BD.DeviceID = D.DeviceID
                WHERE BD.BorrowRequestID = ?
            """, (request_id,))
            devices_rows = cursor.fetchall()
            devices_columns = [col[0] for col in cursor.description]
            r['devices'] = [dict(zip(devices_columns, row)) for row in devices_rows]

        # 2. ตรวจสอบ ReturnRequests (ถ้าไม่พบ BorrowRequest)
        if r is None:
            cursor.execute("""
                SELECT 
                    RR.ReturnRequestID AS BorrowRequestID, 
                    RR.ReturnNumber, 
                    RR.CreatedAt AS BorrowDate,  
                    RR.Status, 
                    RR.ReturnType, 
                    RR.EmployeeCode, 
                    RR.Note, 
                    RR.RequesterID, 
                    RR.ReturnDate 
                FROM ReturnRequests RR
                WHERE RR.ReturnRequestID = ?
            """, (request_id,))
            return_request_data = cursor.fetchone()
            
            if return_request_data:
                r = dict(zip([col[0] for col in cursor.description], return_request_data))
                r['doc_type'] = 'return'
                r['borrow_type'] = r.pop('ReturnType', None) 
                
                # 🛑 FIX: ดึง DeviceImage, AssetNo, SerialNumber จากตาราง Devices
                cursor.execute("""
                    SELECT 
                        RRI.DeviceID, RRI.BorrowHistoryID, D.DeviceName, D.Brand, D.AssetNo, D.SerialNumber, D.Category, D.DeviceImage, D.AssetSubType, RRI.Quantity 
                    FROM ReturnItems RRI 
                    LEFT JOIN Devices D ON RRI.DeviceID = D.DeviceID
                    WHERE RRI.ReturnRequestID = ?
                """, (request_id,))
                devices_rows = cursor.fetchall()
                devices_columns = [col[0] for col in cursor.description]
                r['devices'] = [dict(zip(devices_columns, row)) for row in devices_rows]
                r['RequestNumber'] = r.pop('ReturnNumber', None)
        
        if r is None:
            return jsonify({'error': 'Request not found'}), 404
            
        requester_id = r.get('RequesterID')
        r['Requester'] = {'FullName': 'N/A'} 
        if requester_id:
            cursor.execute("SELECT FullName FROM Users WHERE UserID = ?", (requester_id,))
            requester_name_row = cursor.fetchone()
            if requester_name_row:
                r['Requester']['FullName'] = requester_name_row[0]

        r['borrow_date'] = str(r.pop('BorrowDate', None))
        r['return_date'] = str(r.pop('ReturnDate', None))
        r['note'] = r.pop('Note', None) 
        r['employee_code'] = r.pop('EmployeeCode', None)
        r.pop('RequesterID', None) 
        r.pop('ReturnNumber', None) 

        return jsonify(r)
            
    except Exception as e:
        print(f"!!! CRITICAL INTERNAL SERVER ERROR in get_request_detail (Request ID: {request_id}): {e}")
        return jsonify({'error': f'Internal server error occurred: {str(e)}'}), 500
    finally:
        if conn: conn.close()

# ----------------- API for Borrowed Items (User Return Modal) -----------------
@app.route("/api/my_borrowed_items")
@login_required
def api_my_borrowed_items():
    user_id = session.get("user_id")
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT bh.HistoryID AS BorrowHistoryID, bh.DeviceID, d.DeviceName, d.Brand, d.AssetNo, d.SerialNumber, d.Category, d.AssetSubType, d.DeviceImage,
             bh.BorrowDate, bh.DueDate, bh.Quantity AS BorrowedQty,
             (bh.Quantity - ISNULL((
                 SELECT SUM(rri.Quantity) FROM ReturnItems rri
                 JOIN ReturnRequests rr ON rr.ReturnRequestID = rri.ReturnRequestID
                 WHERE rri.BorrowHistoryID = bh.HistoryID AND rr.Status <> 'cancelled' AND rr.Status <> 'rejected' AND rr.Status <> 'pending'
             ), 0)) AS AvailableReturnQty
        FROM BorrowHistory bh
        JOIN Devices d ON d.DeviceID = bh.DeviceID
        WHERE bh.UserID = ? AND bh.Status = 'borrowed'
    """, (user_id,))
    rows = cursor.fetchall()
    cols = [c[0] for c in cursor.description]
    conn.close()

    items = []
    for r in rows:
        rec = dict(zip(cols, r))
        if rec.get("AvailableReturnQty", 0) > 0:
            items.append({
                "BorrowHistoryID": rec["BorrowHistoryID"],
                "DeviceID": rec["DeviceID"],
                "DeviceName": rec["DeviceName"],
                "Brand": rec["Brand"],
                "AssetNo": rec.get("AssetNo"),
                "SerialNumber": rec.get("SerialNumber"),
                "Category": rec.get("Category"),
                "AssetSubType": rec.get("AssetSubType"),
                "DeviceImage": rec.get("DeviceImage"), 
                "BorrowedQty": rec.get("BorrowedQty", 1),
                "AvailableReturnQty": rec.get("AvailableReturnQty", 1),
                "BorrowDate": str(rec.get("BorrowDate")) if rec.get("BorrowDate") else None,
                "DueDate": str(rec.get("DueDate")) if rec.get("DueDate") else None
            })

    return jsonify({"items": items})

# ----------------- API for Available Devices -----------------
@app.route('/api/devices')
@login_required
def api_devices():
    """
    API endpoint to fetch devices based on various filters (Category, Brand, Model, Status).
    """
    category = request.args.get('category')
    AssetSubType = request.args.get('AssetSubType')
    brand = request.args.get('brand')
    model = request.args.get('model')
    status = request.args.get('status') 
    available_only = request.args.get('available_only')
    
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        # Base SQL query
        sql = """
            SELECT DeviceID, Category, DeviceName, Brand, AssetNo, SerialNumber, 
                    Quantity, Notes, DeviceImage, Status  ,AssetSubType
            FROM Devices 
            WHERE 1=1
        """
        params = []
        
        # 1. Category filter
        if category:
            sql += " AND LOWER(Category)=?"
            params.append(category.lower())

              # 1. Category filter
        if AssetSubType:
            sql += " AND LOWER(AssetSubType)=?"
            params.append(AssetSubType.lower())
            
        # 2. Brand filter
        if brand:
            sql += " AND LOWER(Brand)=?"
            params.append(brand.lower())
            
        # 3. Model/DeviceName search filter
        if model:
            sql += " AND LOWER(DeviceName) LIKE ?"
            params.append(f"%{model.lower()}%")
            
        # 4. Status filter (specific status)
        if status:
            sql += " AND LOWER(Status)=?"
            params.append(status.lower())
            
        # 5. Available Only filter (Overrides specific status if provided, for simplicity)
        if available_only and available_only in ['1','true','True']:
            if not status or status.lower() != 'available': 
                sql += " AND LOWER(Status)='available'"
            
        sql += " ORDER BY DeviceName"
        
        cursor.execute(sql, params)
        rows = rows_to_dicts(cursor, cursor.fetchall())
        
        return jsonify(rows)

    except Exception as e:
        print(f"❌ Error in api_devices: {e}")
        return jsonify({'error': 'Internal server error while fetching devices'}), 500
    finally:
        if conn: conn.close()
# ----------------- Borrow request (AJAX) -----------------
@app.route('/borrow', methods=['POST'])
@login_required
def create_borrow_request():
    conn = None
    try:
        payload = request.get_json(silent=True) 
        if payload is None:
            return jsonify({'error': 'Request body is empty or contains malformed JSON data.'}), 400
            
        user_id = payload.get('user_id') or session.get('user_id')
        note = payload.get('note', '') 
        items = payload.get('items', [])
        
        borrow_type = payload.get('borrow_type', 'self')
        employee_code = payload.get('employee_code')
        borrow_date = payload.get('borrow_date') or None
        return_date = payload.get('return_date') or None

        if not user_id or not items:
            return jsonify({'error': 'user_id และรายการอุปกรณ์ (items) เป็นค่าที่ต้องการ'}), 400

        # สร้าง BorrowRequest หลัก
        request_number = str(uuid.uuid4())[:8] 

        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO BorrowRequests 
            (RequestNumber, RequesterID, RequestDate, Status, Note, BorrowType, EmployeeCode, BorrowDate, ReturnDate)
            OUTPUT INSERTED.BorrowRequestID
            VALUES (?, ?, GETDATE(), 'pending', ?, ?, ?, ?, ?)
        """, (request_number, user_id, note, borrow_type, employee_code, borrow_date, return_date))
        
        result = cursor.fetchone()
        
        if not result or result[0] is None:
            raise Exception("Failed to retrieve new BorrowRequestID using OUTPUT clause.")
            
        borrow_request_id = result[0]
        
        # เพิ่ม BorrowRequestItems (รายการอุปกรณ์)
        success_count = 0
        error_items = []

        for it in items:
            try:
                device_id = int(it.get('device_id')) 
                qty = int(it.get('qty', 1)) 

                cursor.execute("SELECT DeviceID FROM Devices WHERE DeviceID = ?", (device_id,))
                if cursor.fetchone() is None:
                    raise ValueError(f"DeviceID {device_id} not found in Devices table.")


                cursor.execute("""
                    INSERT INTO BorrowRequestItems (BorrowRequestID, DeviceID, Quantity, BorrowDate, ReturnDate) 
                    VALUES (?, ?, ?, ?, ?)
                """, (borrow_request_id, device_id, qty, borrow_date, return_date))


                cursor.execute("""
            UPDATE Devices SET Status = 'Pending Approve Borrowing'  WHERE DeviceID = ?""", (device_id,))
                
                success_count += 1
            except Exception as e:
                error_items.append({'device_id': it.get('device_id'), 'error': str(e)})
                
        if error_items:
            print(f"!!! CRITICAL: Borrow request {borrow_request_id} failed due to item errors: {error_items}")
            conn.rollback()
            return jsonify({
                'error': 'บันทึกรายการอุปกรณ์ไม่สำเร็จ อาจเกิดจากข้อจำกัดฐานข้อมูล',
                'details': error_items
            }), 500
            
        if success_count == 0 and len(items) > 0:
              conn.rollback()
              return jsonify({'error': 'รายการอุปกรณ์ไม่ถูกต้อง (Items Array Empty)'}), 400
            
        # FINAL COMMIT
        conn.commit() 
        
        # AJAX Success Response: ตอบ JSON (Frontend จะเรียก showToast)
        return jsonify({'message': '✅ ส่งคำขอยืมอุปกรณ์เรียบร้อยแล้ว รอการอนุมัติ', 'borrow_request_id': borrow_request_id}), 201

    except Exception as e:
        print(f"Error /borrow (Main Transaction): {e}")
        if conn: conn.rollback() 
        # AJAX Error Response: ตอบ JSON error
        return jsonify({'error': '❌ เกิดข้อผิดพลาดในการสร้างคำขอยืม (Server Error)'}), 500
    finally:
        if conn: conn.close()

# ----------------- Return request (AJAX) -----------------
@app.route('/return_request', methods=['POST'])
@login_required
def create_return_request():
    conn = None
    try:
        # FIX: ตรวจสอบว่ามี JSON หรือไม่ก่อนจะดึง
        if not request.is_json:
            return jsonify({'error': '❌ Unsupported Media Type, must be JSON'}), 415

        payload = request.get_json()
        items = payload.get("items", [])
        note = payload.get("note", "")
        user_id = session.get("user_id")
        return_type = payload.get('return_type', 'self')
        employee_code = payload.get('employee_code')
        return_date_form = payload.get('return_date') 

        if not items:
            return jsonify({"error": "❌ กรุณาเลือกอุปกรณ์ที่จะคืน"}), 400

        conn = get_connection()
        cursor = conn.cursor()
        
        return_number = str(uuid.uuid4())[:8] 
        
        # 1. create return request
        cursor.execute("""
            INSERT INTO ReturnRequests (ReturnNumber, RequesterID, CreatedAt, Status, Note, ReturnType, EmployeeCode, ReturnDate)
            OUTPUT INSERTED.ReturnRequestID
            VALUES (?, ?, GETDATE(), 'pending', ?, ?, ?, ?)
        """, (return_number, user_id, note, return_type, employee_code, return_date_form))
        
        result = cursor.fetchone()
        if not result or result[0] is None:
            raise Exception("Failed to retrieve new ReturnRequestID using OUTPUT clause.")
            
        return_request_id = result[0]

        # 2. insert items
        for it in items:
            borrow_history_id = it.get('borrow_history_id')
            device_id = it.get('device_id')
            qty = it.get('qty', 1)

            if not borrow_history_id:
                conn.rollback()
                return jsonify({"error": f"❌ BorrowHistoryID เป็นค่าที่จำเป็นสำหรับอุปกรณ์ DeviceID: {device_id}"}), 400
            
            cursor.execute("""
                INSERT INTO ReturnItems (ReturnRequestID, BorrowHistoryID, DeviceID, Quantity)
                VALUES (?, ?, ?, ?)
            """, (return_request_id, borrow_history_id, device_id, qty))

        cursor.execute("""
            UPDATE Devices SET Status = 'Pending Approve Return'  WHERE DeviceID = ?""", (device_id,))

        conn.commit()

        # AJAX Success Response: ตอบ JSON
        return jsonify({"message": "✅ ส่งคำขอคืนอุปกรณ์เรียบร้อยแล้ว รอการอนุมัติ", "return_request_id": return_request_id}), 201 
    except Exception as e:
        print("Error /return_request:", e)
        if conn: 
            conn.rollback() 
        # AJAX Error Response: ตอบ JSON error พร้อม status code 500
        return jsonify({'error': f'❌ เกิดข้อผิดพลาดในการสร้างคำขอคืน (Server Error: {str(e)})'}), 500
    finally:
        if conn: conn.close()
# ----------------- Approve borrow (AJAX) -----------------
@app.route('/admin/approve_borrow', methods=['POST'])
@admin_required
def approve_borrow_request():
    conn = None
    try:
        data = request.get_json()
        request_id = data.get('request_id')
        device_ids = data.get('device_ids') 

        admin_id = session.get('user_id')

        if not request_id or not device_ids:
            return jsonify({'error': 'request_id และ device_ids เป็นค่าที่ต้องการ'}), 400

        conn = get_connection()
        cursor = conn.cursor()

        # 1. ดึงข้อมูลคำขอหลัก (Requester, BorrowDate, ReturnDate) เพียงครั้งเดียว
        cursor.execute("""
            SELECT RequesterID, BorrowDate, ReturnDate
            FROM BorrowRequests
            WHERE BorrowRequestID = ? AND Status = 'pending'
        """, (request_id,))
        main_request_info = cursor.fetchone()

        if not main_request_info:
            return jsonify({'error': 'ไม่พบคำขอที่รออนุมัติ'}), 404
            
        user_id, borrow_date_req, return_date_req = main_request_info
        
        # 2. 🎯 วนซ้ำและอนุมัติทีละ Device ID
        for device_id in device_ids:
            
            # 2.1 ดึง Quantity
            cursor.execute("""
                SELECT Quantity
                FROM BorrowRequestItems
                WHERE BorrowRequestID = ? AND DeviceID = ?
            """, (request_id, device_id))
            
            qty_row = cursor.fetchone()
            if not qty_row: continue 

            item_quantity = qty_row[0]

            # 2.2 เพิ่ม BorrowHistory
            cursor.execute("""
                INSERT INTO BorrowHistory (BorrowRequestID, DeviceID, UserID, BorrowDate, DueDate, Status, Quantity)
                VALUES (?, ?, ?, ?, ?, 'borrowed', ?)
            """, (request_id, device_id, user_id, borrow_date_req, return_date_req, item_quantity))

            # 2.3 อัปเดต Devices
            cursor.execute("UPDATE Devices SET Status = 'borrowed' WHERE DeviceID = ?", (device_id,))
            
            # 2.4 บันทึก InventoryHistory
            quantity_change = -item_quantity
            cursor.execute("""
                INSERT INTO InventoryHistory (DeviceID, ChangeType, ChangedBy, ChangedAt, Note, QuantityChange)
                VALUES (?, 'borrowed', ?, GETDATE(), 'Approved borrow', ?)
            """, (device_id, admin_id, quantity_change)) 
        
        # 3. อัปเดตสถานะคำขอหลัก (BorrowRequests)
        cursor.execute("""
            UPDATE BorrowRequests
            SET Status = 'approved', ApprovedBy = ?, ApprovedAt = GETDATE()
            WHERE BorrowRequestID = ?
        """, (admin_id, request_id))


        conn.commit()
        # AJAX Success Response: ตอบ JSON (Frontend จะเรียก showToast)
        return jsonify({'message': '✅ อนุมัติการยืมอุปกรณ์เรียบร้อยแล้ว'}), 200

    except Exception as e:
        print(f"Error /approve_borrow: {e}")
        if conn: conn.rollback()
        # AJAX Error Response: ตอบ JSON error
        return jsonify({'error': '❌ เกิดข้อผิดพลาดในการอนุมัติการยืม'}), 500
    finally:
        if conn: conn.close()

# ----------------- Admin approve return (AJAX) -----------------
@app.route('/admin/approve_return', methods=['POST'])
@admin_required
def approve_return_request():
    conn = None
    try:
        if request.is_json:
            payload = request.get_json()
            borrow_history_ids = payload.get('borrow_history_ids', [])
            return_request_id = payload.get('return_request_id')
        else:
            return jsonify({'error': 'Invalid request format'}), 400

        admin_id = session.get('user_id')
        if not borrow_history_ids:
            return jsonify({'error': 'borrow_history_ids required'}), 400

        conn = get_connection()
        cursor = conn.cursor()
        
        # อัปเดตสถานะคำขอคืน (ReturnRequest) เป็น approved
        if return_request_id:
              cursor.execute("UPDATE ReturnRequests SET Status='approved' WHERE ReturnRequestID=?", (return_request_id,))

        for bh_id in borrow_history_ids:
            # 1. ดึงข้อมูลจาก BorrowHistory
            cursor.execute("""
                SELECT DeviceID, Quantity 
                FROM BorrowHistory
                WHERE HistoryID=? AND Status='borrowed'
            """, (bh_id,))
            row = cursor.fetchone()
            if not row: continue
            device_id, item_quantity = row

            # 2. อัปเดต BorrowHistory
            cursor.execute("""
                UPDATE BorrowHistory
                SET Status='returned', ReturnDate=GETDATE()
                WHERE HistoryID=?
            """, (bh_id,))

            # 3. อัปเดต Devices
            cursor.execute("UPDATE Devices SET Status='available' WHERE DeviceID=?", (device_id,))

            # 4. บันทึก InventoryHistory
            quantity_change = item_quantity
            cursor.execute("""
                INSERT INTO InventoryHistory (DeviceID, ChangeType, ChangedBy, ChangedAt, Note, QuantityChange)
                VALUES (?, 'return', ?, GETDATE(), 'Approved return', ?)
            """, (device_id, admin_id, quantity_change))

        conn.commit()
        # AJAX Success Response: ตอบ JSON (Frontend จะเรียก showToast)
        return jsonify({'message': '✅ อนุมัติการคืนอุปกรณ์เรียบร้อยแล้ว'})
        
    except Exception as e:
        print("Error /approve_return:", e)
        if conn: conn.rollback()
        # AJAX Error Response: ตอบ JSON error
        return jsonify({'error': '❌ เกิดข้อผิดพลาดในการอนุมัติการคืน'}), 500
    finally:
        if conn: conn.close()

# ----------------- API for Pending Requests (Admin View) -----------------
@app.route('/api/pending_borrows')
@admin_required
def api_pending_borrows():
    conn = get_connection()
    cursor = conn.cursor()
    
    cursor.execute("""
        -- 1. คำขอยืม
        SELECT 
            r.BorrowRequestID, r.RequestDate, r.Note, r.Status, r.BorrowType, r.EmployeeCode,
            u.UserID, u.FullName, i.DeviceID, d.DeviceName, d.Brand, i.Quantity, 'borrow' AS doc_type
        FROM BorrowRequests AS r
        INNER JOIN Users AS u ON r.RequesterID = u.UserID
        LEFT JOIN BorrowRequestItems AS i ON i.BorrowRequestID = r.BorrowRequestID
        LEFT JOIN Devices AS d ON d.DeviceID = i.DeviceID
        WHERE LOWER(r.Status) IN ('pending', 'pending_borrow', N'รออนุมัติยืม')

        UNION ALL
        
        -- 2. คำขอคืน
        SELECT
            rr.ReturnRequestID AS BorrowRequestID, rr.CreatedAt AS RequestDate, rr.Note, rr.Status,
            rr.ReturnType AS BorrowType, rr.EmployeeCode, u.UserID, u.FullName,
            rri.DeviceID, d.DeviceName, d.Brand, rri.Quantity, 'return' AS doc_type
        FROM ReturnRequests AS rr
        INNER JOIN Users AS u ON rr.RequesterID = u.UserID
        LEFT JOIN ReturnItems AS rri ON rri.ReturnRequestID = rr.ReturnRequestID
        LEFT JOIN Devices AS d ON d.DeviceID = rri.DeviceID
        WHERE LOWER(rr.Status) IN ('pending', 'pending_return', N'รออนุมัติคืน')
        ORDER BY RequestDate ASC;
    """)
    rows = rows_to_dicts(cursor, cursor.fetchall())
    conn.close()

    grouped = {}
    for r in rows:
        rid = r['BorrowRequestID']
        if rid not in grouped:
            grouped[rid] = {
                'BorrowRequestID': rid, 'RequestDate': r['RequestDate'], 'Note': r.get('Note'), 'Status': r.get('Status'),
                'BorrowType': r.get('BorrowType'), 'EmployeeCode': r.get('EmployeeCode'), 
                'Requester': {'UserID': r['UserID'], 'FullName': r['FullName']},
                'Items': [], 'doc_type': r.get('doc_type')
            }
        if r.get('DeviceID'):
            grouped[rid]['Items'].append({
                'DeviceID': r['DeviceID'], 'DeviceName': r['DeviceName'], 'Brand': r['Brand'], 'Quantity': r['Quantity']
            })

    return jsonify(list(grouped.values()))

# ----------------- API for Pending Requests (User View) -----------------
@app.route('/api/my_pending_requests')
@login_required
def api_my_pending_requests():
    conn = get_connection()
    cursor = conn.cursor()
    
    user_id = session.get('user_id')

    cursor.execute("""
        -- 1. คำขอยืม
        SELECT 
            r.BorrowRequestID, r.RequestDate, r.Note, r.Status, r.BorrowType, r.EmployeeCode,
            u.UserID, u.FullName, i.DeviceID, d.DeviceName, d.Brand, i.Quantity, 'borrow' AS doc_type
        FROM BorrowRequests AS r
        INNER JOIN Users AS u ON r.RequesterID = u.UserID
        LEFT JOIN BorrowRequestItems AS i ON i.BorrowRequestID = r.BorrowRequestID
        LEFT JOIN Devices AS d ON d.DeviceID = i.DeviceID
        WHERE r.RequesterID = ? AND LOWER(r.Status) IN ('pending', 'pending_borrow', N'รออนุมัติยืม')

        UNION ALL
        
        -- 2. คำขอคืน
        SELECT
            rr.ReturnRequestID AS BorrowRequestID, rr.CreatedAt AS RequestDate, rr.Note, rr.Status,
            rr.ReturnType AS BorrowType, rr.EmployeeCode, u.UserID, u.FullName,
            rri.DeviceID, d.DeviceName, d.Brand, rri.Quantity, 'return' AS doc_type
        FROM ReturnRequests AS rr
        INNER JOIN Users AS u ON rr.RequesterID = u.UserID
        LEFT JOIN ReturnItems AS rri ON rri.ReturnRequestID = rr.ReturnRequestID
        LEFT JOIN Devices AS d ON d.DeviceID = rri.DeviceID
        WHERE rr.RequesterID = ? AND LOWER(rr.Status) IN ('pending', 'pending_return', N'รออนุมัติคืน')
        ORDER BY RequestDate ASC;
    """, (user_id, user_id)) 

    rows = rows_to_dicts(cursor, cursor.fetchall())
    conn.close()

    grouped = {}
    for r in rows:
        rid = r['BorrowRequestID']
        if rid not in grouped:
            grouped[rid] = {
                'BorrowRequestID': rid, 'RequestDate': r['RequestDate'], 'Note': r.get('Note'), 'Status': r.get('Status'),
                'BorrowType': r.get('BorrowType'), 'EmployeeCode': r.get('EmployeeCode'), 
                'Requester': {'UserID': r['UserID'], 'FullName': r['FullName']},
                'Items': [], 'doc_type': r.get('doc_type')
            }
        if r.get('DeviceID'):
            grouped[rid]['Items'].append({
                'DeviceID': r['DeviceID'], 'DeviceName': r['DeviceName'], 'Brand': r['Brand'], 'Quantity': r['Quantity']
            })

    return jsonify(list(grouped.values()))

# ----------------- API Endpoint สำหรับลบคำขอ (Admin) (AJAX) -----------------
@app.route('/api/delete_request/<int:request_id>', methods=['DELETE'])
@admin_required
def delete_request(request_id):
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # 1. ตรวจสอบว่าเป็น BorrowRequest หรือ ReturnRequest
        cursor.execute("SELECT Status FROM BorrowRequests WHERE BorrowRequestID = ?", (request_id,))
        borrow_req = cursor.fetchone()
        
        if borrow_req:
            cursor.execute("DELETE FROM BorrowRequestItems WHERE BorrowRequestID = ?", (request_id,))
            rows_deleted = cursor.execute("DELETE FROM BorrowRequests WHERE BorrowRequestID = ?", (request_id,)).rowcount
        else:
            cursor.execute("SELECT Status FROM ReturnRequests WHERE ReturnRequestID = ?", (request_id,))
            return_req = cursor.fetchone()
            if return_req:
                cursor.execute("DELETE FROM ReturnItems WHERE ReturnRequestID = ?", (request_id,))
                rows_deleted = cursor.execute("DELETE FROM ReturnRequests WHERE ReturnRequestID = ?", (request_id,)).rowcount
            else:
                rows_deleted = 0
                
        if rows_deleted == 0:
             return jsonify({"error": "ไม่พบคำขอที่ต้องการลบ"}), 404

        conn.commit()
        # AJAX Success Response: ตอบ JSON (Frontend จะเรียก showToast)
        return jsonify({'message': '✅ คำขอถูกลบเรียบร้อยแล้ว'}), 200

    except Exception as e:
        print(f"Error deleting request {request_id}: {e}")
        if conn: conn.rollback()
        # AJAX Error Response: ตอบ JSON error
        return jsonify({'error': f'❌ เกิดข้อผิดพลาดในการลบคำขอ: {str(e)}'}), 500
    finally:
        if conn: conn.close()

# ----------------- Report damage (AJAX) -----------------
@app.route('/damage', methods=['POST'])
@login_required
def report_damage():
    conn = None
    try:
        # ... (โค้ด logic รายงานความเสียหาย) ...
        device_id = request.form.get('device_id')
        user_id = request.form.get('user_id') or session.get('user_id')
        description = request.form.get('description', '')
        severity = request.form.get('severity', '')
        amount = request.form.get('amount')
        
        if not device_id: return jsonify({'error': 'device_id required'}), 400
        try: device_id = int(device_id)
        except: return jsonify({'error': 'invalid device_id'}), 400
            
        amount_val = None
        if amount:
            try: amount_val = float(amount)
            except: return jsonify({'error': 'invalid amount'}), 400
                
        conn = get_connection()
        cursor = conn.cursor()
        
        cursor.execute("INSERT INTO DamageReports (DeviceID, ReportedBy, ReportDate, Description, Severity) VALUES (?, ?, GETDATE(), ?, ?)", (device_id, user_id, description, severity))
        conn.commit()
        cursor.execute("SELECT SCOPE_IDENTITY();")
        damage_report_id = cursor.fetchone()[0]
        
        if amount_val is not None:
            cursor.execute("INSERT INTO DamageBills (DamageReportID, Amount, IssuedDate) VALUES (?, ?, GETDATE())", (damage_report_id, amount_val))
        
        conn.commit()
        conn.close()
        
        # AJAX Success Response: ตอบ JSON (Frontend จะเรียก showToast)
        return jsonify({'message': '✅ รายงานความเสียหายเรียบร้อยแล้ว', 'damage_report_id': damage_report_id})

    except Exception as e:
        print("Error /damage:", e)
        if conn: conn.rollback()
        # AJAX Error Response: ตอบ JSON error
        return jsonify({'error': '❌ เกิดข้อผิดพลาดในการรายงานความเสียหาย'}), 500
    finally:
        if conn: conn.close()

# ============================================================
# 🟢 1. NEW: Helper function to fetch Asset Type Codes
#    (ใช้ตาราง AssetType)
# ============================================================

def get_asset_types_with_codes():
    """
    ดึง AssetTypeCode และ AssetTypeName ทั้งหมด
    """
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        # 🟢 ยืนยัน: ใช้ชื่อตาราง AssetType
        cursor.execute("SELECT AssetTypeCode, AssetTypeName FROM AssetType ORDER BY AssetTypeName")
        
        # คืนค่าเป็น List of Dictionaries ที่มี 'Code' (AssetTypeCode) และ 'Name' (AssetTypeName)
        types = [{"Code": row[0], "Name": row[1]} for row in cursor.fetchall()]
    except Exception as e:
        print("❌ Error loading Asset Type Codes:", e)
        types = []
    finally:
        conn.close()
    return types


# ============================================================
# 🟢 2. MODIFIED: Helper function to fetch Asset SubTypes
#    (แก้ไขชื่อตารางจาก AssetSubTypeCode เป็น AssetSubType)
# ============================================================
def get_asset_subtypes(asset_type_code=None):
    """
    ดึงรายการ AssetSubTypeCode และ AssetSubTypeName
    ถ้ามี asset_type_code จะกรองตาม RefAssetTypeCode
    """
    conn = get_connection()
    cursor = conn.cursor()
    
    query = """
    SELECT 
        AssetSubTypeCode, 
        AssetSubTypeName, 
        RefAssetTypeCode 
    FROM 
        AssetSubType 
    """ # 🟢 แก้ไข: เปลี่ยนชื่อตารางเป็น AssetSubType
    params = []
    
    if asset_type_code:
        query += " WHERE RefAssetTypeCode = ?"
        params.append(asset_type_code)
        
    cursor.execute(query, params)
    subtypes = [{"Code": row[0], "Name": row[1], "RefCode": row[2]} for row in cursor.fetchall()]
    conn.close()
    return subtypes

# --------------------------------------------------------------------------------

# 🟢 3. API Endpoint สำหรับ AJAX (โค้ดเดิม)
@app.route('/api/asset_subtypes/<asset_type_code>')
@login_required # หรือ @admin_required
def api_asset_subtypes(asset_type_code):
    subtypes = get_asset_subtypes(asset_type_code)
    # คืนค่าเป็น JSON
    return jsonify(subtypes)

# ----------------- Admin Device Management -----------------

@app.route('/admin/devices')
@admin_required
def admin_devices():
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # 1. คำนวณค่า Summary สำหรับแสดงใน Card (Total, Available, Borrowed, Repair)
        total_items = 0
        available_items = 0
        borrowed_items = 0
        maintenance_items = 0
        
        try:
            # รวมจำนวนพัสดุทั้งหมด
            cursor.execute("SELECT ISNULL(SUM(Quantity), 0) FROM Devices")
            total_items = cursor.fetchone()[0]

            # รวมจำนวนพัสดุที่พร้อมใช้งาน
            cursor.execute("SELECT ISNULL(SUM(Quantity), 0) FROM Devices WHERE LOWER(Status) = 'available'")
            available_items = cursor.fetchone()[0]

            # รวมจำนวนพัสดุที่ถูกยืมอยู่
            cursor.execute("SELECT ISNULL(SUM(Quantity), 0) FROM Devices WHERE LOWER(Status) = 'borrowed'")
            borrowed_items = cursor.fetchone()[0]

            # รวมจำนวนพัสดุที่อยู่ระหว่างซ่อมบำรุง
            cursor.execute("""
                SELECT ISNULL(SUM(Quantity), 0) FROM Devices 
                WHERE LOWER(Status) IN ('maintenance', 'repair', 'repairing', 'under_repair')
            """)
            maintenance_items = cursor.fetchone()[0]
        except Exception as e:
            print(f"⚠️ Warning: Summary calculation error: {e}")

        # 2. ดึงรายการอุปกรณ์ทั้งหมด (รวม AssetSubType)
        cursor.execute("""
            SELECT 
                DeviceID, DeviceName, Category, AssetSubType, Brand, 
                AssetNo, SerialNumber, Quantity, Status, Notes, DeviceImage 
            FROM Devices 
            ORDER BY DeviceID DESC
        """)
        devices = rows_to_dicts(cursor, cursor.fetchall())
        
        # 3. ดึงประเภทพัสดุ (Asset Types) สำหรับใช้ใน Dropdown ของ Modal (Add/Edit)
        # 🟢 แนะนำ: ใช้ฟังก์ชัน get_asset_types_with_codes() ที่คุณมีอยู่แล้ว หรือดึงสดแบบนี้
        cursor.execute("SELECT AssetTypeCode, AssetTypeName FROM AssetType ORDER BY AssetTypeName")
        asset_types = [{"Code": row[0], "Name": row[1]} for row in cursor.fetchall()]

        # 4. ส่งข้อมูลทั้งหมดไปยัง Template
        return render_template('admin_devices.html', 
            devices=devices,
            asset_types=asset_types,
            total_items=total_items,
            available_items=available_items,
            borrowed_items=borrowed_items,
            maintenance_items=maintenance_items
        )

    except Exception as e:
        print(f"❌ Error in admin_devices: {e}")
        flash(f"เกิดข้อผิดพลาดในการโหลดข้อมูลพัสดุ: {e}", "danger")
        return render_template('admin_devices.html', devices=[], asset_types=[])
    finally:
        if conn:
            conn.close()


@app.route('/admin/delete_device/<int:device_id>', methods=['POST'])
@admin_required
def delete_device(device_id):
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # 1. ตรวจสอบสถานะการยืม/ถูกร้องขอก่อนลบ
        cursor.execute("SELECT COUNT(*) FROM BorrowRequestItems WHERE DeviceID=?", (device_id,))
        count_requests = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM BorrowHistory WHERE DeviceID=? AND Status='borrowed'", (device_id,))
        count_borrowed = cursor.fetchone()[0]

        if count_requests > 0 or count_borrowed > 0:
            flash("❌ ล้มเหลว: อุปกรณ์นี้อยู่ระหว่างยืมไม่สามารถลบได้", "danger")
            return redirect(url_for('admin_devices'))
            
        # 2. ดึงชื่อไฟล์รูปภาพก่อนลบข้อมูลเพื่อลบไฟล์จริงออกจาก Folder
        cursor.execute("SELECT DeviceImage FROM Devices WHERE DeviceID=?", (device_id,))
        row = cursor.fetchone()
        if row and row[0]:
            image_path = os.path.join(app.config['UPLOAD_FOLDER'], row[0]) 
            if os.path.exists(image_path):
                try: os.remove(image_path)
                except Exception as e: print(f"Error deleting file: {e}")

        # 3. ลบข้อมูลที่เกี่ยวข้อง (Child Tables ก่อน Master Table)
        cursor.execute("DELETE FROM ReturnItems WHERE DeviceID=?", (device_id,))
        cursor.execute("DELETE FROM BorrowRequestItems WHERE DeviceID=?", (device_id,))
        cursor.execute("DELETE FROM InventoryHistory WHERE DeviceID=?", (device_id,))
        cursor.execute("DELETE FROM BorrowHistory WHERE DeviceID=?", (device_id,)) 
        cursor.execute("DELETE FROM Devices WHERE DeviceID=?", (device_id,))
        
        conn.commit() 
        flash("✅ ลบอุปกรณ์เรียบร้อยแล้ว", "success")
        return redirect(url_for('admin_devices'))

    except Exception as e:
        print(f"❌ Error deleting device {device_id}: {e}")
        if conn: conn.rollback()
        error_msg = str(e)
        if 'REFERENCE constraint' in error_msg or '23000' in error_msg:
            flash("❌ ล้มเหลว: ข้อมูลอ้างอิงในตารางลูกขัดแย้ง กรุณาลบรายการยืมที่เกี่ยวข้องทั้งหมดก่อน", "danger")
        else:
            flash(f"❌ ล้มเหลวในการลบอุปกรณ์: {e}", "danger")
        return redirect(url_for('admin_devices'))
    finally:
        if conn:
            try: conn.close()
            except: pass

import os
import uuid
from flask import request, jsonify, flash, url_for
# สมมติว่ามีการนำเข้าฟังก์ชันตรวจสอบสิทธิ์และฐานข้อมูลไว้แล้ว

@app.route('/admin/update_device', methods=['POST'])
@admin_required
def update_device():
    """
    BORROW SYSTEM: ULTIMATE PROFESSIONAL BACKEND SERVICE
    MODULE: UPDATE DEVICE DATA INTEGRITY ENGINE
    DESCRIPTION: จัดการการอัปเดตข้อมูลพัสดุ พร้อมระบบตรวจสอบความถูกต้องและจัดการไฟล์ภาพ
    """
    conn = None
    try:
        # [1] การสกัดข้อมูลจาก Request Form (Extraction Phase)
        device_id = request.form.get('DeviceID')
        device_type = request.form.get('DeviceType')  # ใช้เป็นค่า Category
        model_name = request.form.get('ModelName')
        brand = request.form.get('Brand')
        assetno = request.form.get('AssetNo')
        serial = request.form.get('SerialNumber')
        quantity = request.form.get('Quantity')
        item_note = request.form.get('ItemNote')
        asset_subtype = request.form.get('AssetSubType') 
        status = request.form.get('Status') 
        image = request.files.get('DeviceImage')

        # [2] ระบบตรวจสอบความปลอดภัยเบื้องต้น (Validation Guard)
        if not device_id:
            return jsonify({'success': False, 'error': '❌ CRITICAL: Missing Device Identifier'}), 400
            
        if not device_type or not model_name:
            return jsonify({'success': False, 'error': '❌ ข้อมูลไม่ครบถ้วน: กรุณาระบุประเภทและชื่อรุ่น'}), 400

        conn = get_connection()
        cursor = conn.cursor()

        # [3] การตรวจสอบสถานะปัจจุบัน (Consistency Check)
        # ดึงสถานะเดิมเพื่อป้องกันการบันทึกค่าว่างหากฟิลด์ใน UI ถูก Disable
        cursor.execute("SELECT Status, DeviceImage FROM Devices WHERE DeviceID=?", (device_id,))
        current_data = cursor.fetchone()
        
        if not current_data:
            return jsonify({'success': False, 'error': '❌ ไม่พบข้อมูลพัสดุในระบบ'}), 404
            
        original_status = current_data[0]
        original_image = current_data[1]

        # ป้องกันค่า NULL Status กรณี Dropdown ถูกปิดในหน้า UI
        final_status = status if status else original_status

        # [4] การประมวลผลไฟล์ภาพ (Professional Image Pipeline)
        filename = None
        if image and allowed_file(image.filename):
            # ลบไฟล์ภาพเก่าออกจากที่เก็บข้อมูล (Storage Cleanup)
            if original_image:
                old_file_path = os.path.join(app.config['UPLOAD_FOLDER'], original_image)
                if os.path.exists(old_file_path):
                    try:
                        os.remove(old_file_path)
                    except Exception as clean_err:
                        print(f"Warning: Cleanup failed for {old_file_path}: {clean_err}")

            # บันทึกไฟล์ภาพใหม่ด้วยชื่อที่สุ่มขึ้น (UUID Isolation)
            file_extension = image.filename.rsplit('.', 1)[1].lower()
            filename = f"asset_{uuid.uuid4().hex}.{file_extension}"
            save_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            
            # ตรวจสอบความปลอดภัยของโฟลเดอร์ปลายทาง
            os.makedirs(os.path.dirname(save_path), exist_ok=True)
            image.save(save_path)
            
        # [5] การเขียนข้อมูลลงฐานข้อมูล (Persistence Layer)
        # แบ่งคำสั่ง SQL ตามเงื่อนไขการอัปเดตรูปภาพ
        if filename:
            sql_query = """
                UPDATE Devices
                SET DeviceName=?, Category=?, AssetSubType=?, Brand=?, AssetNo=?, SerialNumber=?, 
                    Quantity=?, Notes=?, Status=?, DeviceImage=? 
                WHERE DeviceID=?
            """
            sql_params = (model_name, device_type, asset_subtype, brand, assetno, serial, 
                          quantity, item_note, final_status, filename, device_id)
        else:
            sql_query = """
                UPDATE Devices
                SET DeviceName=?, Category=?, AssetSubType=?, Brand=?, AssetNo=?, SerialNumber=?, 
                    Quantity=?, Notes=?, Status=? 
                WHERE DeviceID=?
            """
            sql_params = (model_name, device_type, asset_subtype, brand, assetno, serial, 
                          quantity, item_note, final_status, device_id)

        cursor.execute(sql_query, sql_params)
        conn.commit()

        # [6] การตอบกลับ (Response Delivery)
        return jsonify({
            "success": True, 
            "message": "✅ บันทึกการเปลี่ยนแปลงพัสดุเรียบร้อยแล้ว",
            "device_id": device_id
        })
        
    except Exception as server_err:
        print(f"❌ INTERNAL SERVER ERROR (Update Device): {server_err}")
        if conn:
            conn.rollback()
        return jsonify({
            'success': False, 
            'error': f'❌ เกิดข้อผิดพลาดทางเทคนิค: {str(server_err)}'
        }), 500
        
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass
# ----------------------------------------------------------------------
# 🎯 1. หน้าจัดการข้อมูลพนักงาน (Admin User Management View)
# ----------------------------------------------------------------------
@app.route('/admin/users')
@admin_required
def admin_users():
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # 1. ดึงข้อมูลพนักงานทั้งหมด
        cursor.execute("""
            SELECT UserID, EmployeeCode, FullName, Email, Phone,
                   Department, Position, RoleID
            FROM Users ORDER BY UserID ASC
        """)
        rows = cursor.fetchall()
        columns = [c[0] for c in cursor.description]
        
        role_map = {1: 'พนักงาน (User)', 2: 'HR', 3: 'Admin'}
        users = []
        for row in rows:
            u = dict(zip(columns, row))
            u['Role'] = int(u.get('RoleID') or 1)
            u['RoleName'] = role_map.get(u['Role'], 'Unknown')
            users.append(u)

        # 2. ดึงโครงสร้างแผนกและตำแหน่งจาก Database (Dynamic Structure)
        cursor.execute("SELECT DepartmentName, PositionsData FROM Department ORDER BY DepartmentName ASC")
        dept_rows = cursor.fetchall()
        structure = {}
        for d_name, p_json in dept_rows:
            try:
                # แปลง JSON String จาก PositionsData กลับเป็น List ของ Python
                structure[d_name] = json.loads(p_json) if p_json else []
            except:
                structure[d_name] = []

        return render_template('admin_users.html', users=users, structure=structure)
    except Exception as e:
        print(f"❌ admin_users error: {e}")
        return render_template('admin_users.html', users=[], structure={})
    finally:
        conn.close()

# ----------------------------------------------------------------------
# 🎯 2. API: ดึงรายละเอียดผู้ใช้เดี่ยว (สำหรับ Modal แก้ไข)
# ----------------------------------------------------------------------
@app.route('/api/user/<int:user_id>')
@admin_required
def api_get_user_detail(user_id):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT UserID, EmployeeCode, FullName, Email, Phone,
                   Department, Position, RoleID AS Role
            FROM Users WHERE UserID = ?
        """, (user_id,))
        row = cursor.fetchone()
        if not row:
            return jsonify({'error': 'ไม่พบผู้ใช้'}), 404

        user = dict(zip([c[0] for c in cursor.description], row))
        user['Role'] = int(user['Role'] or 1)
        return jsonify(user)
    except Exception as e:
        print(f"❌ api_get_user_detail error: {e}")
        return jsonify({'error': 'server error'}), 500
    finally:
        conn.close()

# ----------------------------------------------------------------------
# 🎯 3. Endpoint: บันทึกการแก้ไขข้อมูลผู้ใช้
# ----------------------------------------------------------------------
@app.route('/api/user/update', methods=['POST'])
@admin_required
def api_update_user():
    data = request.get_json()
    try:
        user_id = data.get('UserID')
        fullname = data.get('fullname')
        employeecode = data.get('employeecode')
        email = data.get('email')
        phone = data.get('phone')
        department = data.get('department')
        position = data.get('position')
        role = int(data.get('role'))
        new_password = data.get('new_password')

        if not all([user_id, fullname, employeecode]):
            return jsonify({'success': False, 'message': 'ข้อมูลสำคัญไม่ครบ'}), 400

        conn = get_connection()
        cursor = conn.cursor()

        # ตรวจสอบรหัสพนักงานซ้ำ
        cursor.execute("SELECT UserID FROM Users WHERE EmployeeCode = ? AND UserID != ?", (employeecode, user_id))
        if cursor.fetchone():
            return jsonify({'success': False, 'message': 'รหัสพนักงานซ้ำกับผู้อื่น'}), 400

        sql = """
            UPDATE Users SET
                FullName = ?, EmployeeCode = ?, Email = ?, Phone = ?,
                Department = ?, Position = ?, RoleID = ?
        """
        params = [fullname, employeecode, email, phone, department, position, role]

        if new_password:
            if len(new_password) < 6:
                return jsonify({'success': False, 'message': 'รหัสผ่านต้องมี 6 ตัวขึ้นไป'}), 400
            sql += ", PasswordHash = ?"
            params.append(generate_password_hash(new_password))

        sql += " WHERE UserID = ?"
        params.append(user_id)

        cursor.execute(sql, params)
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        print(f"❌ api_update_user error: {e}")
        return jsonify({'success': False, 'message': 'เกิดข้อผิดพลาดภายในระบบ'}), 500
    finally:
        if 'conn' in locals(): conn.close()

# ----------------------------------------------------------------------
# 🎯 4. Endpoint: ลบผู้ใช้
# ----------------------------------------------------------------------
@app.route('/api/user/delete/<int:user_id>', methods=['POST'])
@admin_required
def api_delete_user(user_id):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM Users WHERE UserID = ?", (user_id,))
        if cursor.rowcount == 0:
            return jsonify({'success': False, 'message': 'ไม่พบข้อมูลผู้ใช้'}), 404
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'success': False, 'message': 'ไม่สามารถลบได้เนื่องจากพนักงานมีประวัติการทำรายการในระบบ'}), 500
    finally:
        conn.close()
# ----------------------------------------------------------------------
# 🎯 API: ดึงผู้ใช้ตามแผนก / ตำแหน่ง
# ----------------------------------------------------------------------
@app.route('/api/users/by-department')
@admin_required
def api_users_by_department():
    department = request.args.get('department')
    position = request.args.get('position')

    conn = get_connection()
    cursor = conn.cursor()

    try:
        sql = """
            SELECT 
                UserID, EmployeeCode, FullName, Email, Phone,
                Department, Position, RoleID
            FROM Users
            WHERE 1=1
        """
        params = []

        if department:
            sql += " AND Department = ?"
            params.append(department)

        if position:
            sql += " AND Position = ?"
            params.append(position)

        sql += " ORDER BY FullName"

        cursor.execute(sql, params)
        rows = cursor.fetchall()
        columns = [c[0] for c in cursor.description]

        role_map = {1: 'พนักงาน', 2: 'HR', 3: 'Admin'}
        users = []

        for r in rows:
            u = dict(zip(columns, r))
            role_id = int(u.get('RoleID') or 1)
            u['RoleName'] = role_map.get(role_id, '-')
            users.append(u)

        return jsonify(users)

    except Exception as e:
        print("❌ api_users_by_department:", e)
        return jsonify([]), 500

    finally:
        conn.close()
# ----------------------------------------------------------------------
# 🎯 API: ดึงรายชื่อแผนกทั้งหมดจากตาราง Department
# ----------------------------------------------------------------------
@app.route('/api/departments/list')
@admin_required
def api_get_department_list():
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ดึงเฉพาะ DepartmentName จากตาราง Department
        cursor.execute("SELECT DepartmentName FROM Department ORDER BY DepartmentName ASC")
        rows = cursor.fetchall()
        
        # แปลงเป็น Simple List: ["Accounting", "IT", ...]
        departments = [row[0] for row in rows if row[0]]
        return jsonify(departments)
    except Exception as e:
        print("❌ api_get_department_list error:", e)
        return jsonify([]), 500
    finally:
        conn.close()
import json
from flask import request, jsonify


# 🎯 API สำหรับดึงข้อมูลแบบ Flat List (1 แถวต่อ 1 ข้อมูล)
@app.route('/api/manage/departments')
@admin_required
def api_get_manage_departments():
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ดึงข้อมูลรหัสแผนก ชื่อแผนก และตำแหน่ง
        cursor.execute("SELECT DepartmentCode, DepartmentName, PositionsData FROM Department ORDER BY DepartmentCode ASC")
        rows = cursor.fetchall()
        result = []
        for row in rows:
            positions = []
            if row[2]:
                try:
                    positions = json.loads(row[2])
                    if not isinstance(positions, list):
                        positions = [str(positions)]
                except:
                    positions = [row[2]]
            
            result.append({
                "code": row[0], 
                "name": row[1], 
                "positions": positions
            })
        return jsonify(result)
    finally:
        conn.close()

# 🎯 API สำหรับลบแผนก (เพิ่มใหม่)
@app.route('/api/manage/delete-department/<string:dept_code>', methods=['POST'])
@admin_required
def api_delete_department(dept_code):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ตรวจสอบก่อนว่ามีพนักงานสังกัดแผนกนี้หรือไม่ (เพื่อป้องกันปัญหาข้อมูลกำพร้า)
        # โดยคุณต้องดึงชื่อแผนกมาจากรหัสก่อนเพื่อไปเช็คในตาราง Users
        cursor.execute("SELECT DepartmentName FROM Department WHERE DepartmentCode = ?", (dept_code,))
        row = cursor.fetchone()
        if row:
            dept_name = row[0]
            cursor.execute("SELECT COUNT(*) FROM Users WHERE Department = ?", (dept_name,))
            if cursor.fetchone()[0] > 0:
                return jsonify({"error": "ไม่สามารถลบได้ เนื่องจากมีพนักงานสังกัดแผนกนี้อยู่"}), 400

        cursor.execute("DELETE FROM Department WHERE DepartmentCode = ?", (dept_code,))
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()

# 🎯 API สำหรับบันทึกหรือแก้ไข (1 รหัส ต่อ 1 ตำแหน่ง)
@app.route('/api/manage/save-department', methods=['POST'])
@admin_required
def api_save_department():
    data = request.json
    dept_code = data.get('code')
    dept_name = data.get('name')
    positions = data.get('positions') # ส่งมาเป็น list ['Position Name']
    positions_json = json.dumps(positions, ensure_ascii=False)

    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ตรวจสอบว่ามีรหัสนี้อยู่แล้วหรือไม่
        cursor.execute("SELECT COUNT(*) FROM Department WHERE DepartmentCode = ?", (dept_code,))
        exists = cursor.fetchone()[0] > 0
        
        if exists:
            cursor.execute("""
                UPDATE Department 
                SET DepartmentName = ?, PositionsData = ?, UpdatedAt = GETDATE() 
                WHERE DepartmentCode = ?
            """, (dept_name, positions_json, dept_code))
        else:
            cursor.execute("""
                INSERT INTO Department (DepartmentCode, DepartmentName, PositionsData, CreatedAt) 
                VALUES (?, ?, ?, GETDATE())
            """, (dept_code, dept_name, positions_json))
            
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()
# ----------------- API for Card Summary (Real-Time Update) -----------------
@app.route('/api/summary_counts', methods=['GET'])
@login_required
def api_summary_counts():
    """
    Returns the core dashboard summary counts (Total, Available, Borrowed, Pending)
    for near real-time update via AJAX/JS.
    """
    role = session.get('role')
    user_id = session.get('user_id')
    
    conn = get_connection()
    cursor = conn.cursor()
    
    is_admin = (role == 3)
    user_filter_bh = f" AND bh.UserID = {user_id}" if not is_admin else ""
    user_filter_req = f" AND RequesterID = {user_id}" if not is_admin else ""

    try:
        # ** ดึงค่าทั้งหมดเหมือนกับใน /dashboard แต่ตอบกลับเป็น JSON **
        
        # 1. Pending Borrow
        pending_borrow_query = f"SELECT COUNT(*) FROM BorrowRequests WHERE Status='pending' {user_filter_req}"
        cursor.execute(pending_borrow_query)
        pending_borrow = cursor.fetchone()[0] or 0
        
        # 2. Pending Return
        pending_return_query = f"SELECT COUNT(*) FROM ReturnRequests WHERE Status='pending' {user_filter_req}"
        cursor.execute(pending_return_query)
        pending_return = cursor.fetchone()[0] or 0
        
        # 3. Currently Borrowed
        borrowed_query = f"""
            SELECT ISNULL(SUM(bh.Quantity), 0)
            FROM BorrowHistory bh 
            WHERE bh.Status = 'borrowed' {user_filter_bh}
        """
        cursor.execute(borrowed_query)
        borrowed_items = cursor.fetchone()[0] or 0
        
        # 4. Total Items
        cursor.execute("SELECT ISNULL(SUM(Quantity),0) FROM Devices")
        total_items = cursor.fetchone()[0] or 0
        
        # 5. Available Items
        cursor.execute("SELECT ISNULL(SUM(Quantity),0) FROM Devices WHERE LOWER(Status)='available'")
        available_items = cursor.fetchone()[0] or 0

        
        return jsonify({
            "total_items": total_items,
            "available_items": available_items,
            "borrowed_items": borrowed_items,
            "pending_borrow": pending_borrow,
            "pending_return": pending_return
        }), 200

    except Exception as e:
        print(f"❌ Error fetching summary counts: {e}")
        return jsonify({'error': 'Internal server error fetching summary counts'}), 500
    finally:
        if conn:
            conn.close()
# --- 1. หน้า Setting หลัก (Admin Dashboard) ---
@app.route('/admin/settings')
@admin_required
def admin_settings():
    return render_template('admin_setting.html')
@app.route('/admin/user-info')
@admin_required
def admin_user_info():
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        # 🎯 แก้ไขบรรทัดนี้: เพิ่ม AS Role เข้าไปหลัง RoleID
        cursor.execute("""
            SELECT UserID, EmployeeCode, FullName, Email, Phone, 
                   Department, Position, RoleID AS Role 
            FROM Users
        """)
        users = rows_to_dicts(cursor, cursor.fetchall())
        
        # 2. ดึงข้อมูลโครงสร้างแผนก (เหมือนเดิม)
        cursor.execute("SELECT DepartmentName, PositionsData FROM Department ORDER BY DepartmentName ASC")
        dept_rows = cursor.fetchall()
        structure = {}
        import json
        for d_name, p_json in dept_rows:
            try:
                structure[d_name] = json.loads(p_json) if p_json else []
            except:
                structure[d_name] = []

        # 3. ส่งข้อมูลไปที่ Template
        return render_template('user_info.html', users=users, structure=structure)

    except Exception as e:
        print(f"Error: {e}")
        return render_template('user_info.html', users=[], structure={})
    finally:
        conn.close()

# --- 3. หน้าลงทะเบียนพนักงาน (เพิ่มหน้า GET แยกออกมา) ---
@app.route('/admin/register_page')
@admin_required
def admin_register_page():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DepartmentName, PositionsData FROM Department ORDER BY DepartmentName ASC")
    dept_rows = cursor.fetchall()
    
    # 🎯 แก้ไข: ตรรกะการรวมตำแหน่งงานจากแผนกที่ชื่อซ้ำกัน
    structure = {}
    for name, pos_json in dept_rows:
        try:
            current_positions = json.loads(pos_json) if pos_json else []
            if name in structure:
                # ถ้ามีชื่อแผนกนี้อยู่แล้ว ให้เอาตำแหน่งใหม่ไปรวม (Union)
                structure[name] = list(set(structure[name] + current_positions))
            else:
                structure[name] = current_positions
        except:
            if name not in structure: structure[name] = []
            
    conn.close()
    return render_template('user_register.html', users=[], structure=structure)

# --- 4. หน้าแยกตามแผนก (เพิ่ม Route แยก) ---
@app.route('/admin/departments_view')
@admin_required
def admin_departments_view():
    return render_template('admin_departments.html')
# =======================================================
# 📂 ส่วนจัดการหมวดหมู่ ASSET (VIEW, ADD, DELETE, UPDATE)
# =======================================================

@app.route('/admin/asset-types')
@admin_required
def admin_asset_types():
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        
        # 1. ดึงหมวดหมู่หลักทั้งหมด
        cursor.execute("SELECT AssetTypeCode, AssetTypeName FROM AssetType ORDER BY AssetTypeCode")
        asset_types = [{"Code": row[0], "Name": row[1]} for row in cursor.fetchall()]

        # 2. ดึงหมวดหมู่ย่อยทั้งหมด พร้อม Mapping กับหมวดหมู่หลัก
        cursor.execute("""
            SELECT s.AssetSubTypeCode, s.AssetSubTypeName, s.RefAssetTypeCode, t.AssetTypeName
            FROM AssetSubType s
            JOIN AssetType t ON s.RefAssetTypeCode = t.AssetTypeCode
            ORDER BY s.AssetSubTypeCode
        """)
        sub_types = [
            {"SubCode": row[0], "SubName": row[1], "MainCode": row[2], "MainName": row[3]} 
            for row in cursor.fetchall()
        ]

        return render_template('admin_asset_types.html', 
                               asset_types=asset_types,
                               sub_types=sub_types)
    except Exception as e:
        print(f"❌ Error: {e}")
        return render_template('admin_asset_types.html', asset_types=[], sub_types=[])
    finally:
        if conn: conn.close()

# --- 🎯 API: เพิ่มหมวดหมู่หลัก (AssetType) ---
@app.route('/api/manage/save-asset-type', methods=['POST'])
@admin_required
def api_save_asset_type():
    data = request.json
    main_name = data.get('main_name')
    
    if not main_name:
        return jsonify({"error": "กรุณาระบุชื่อหมวดหมู่หลัก"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT MAX(AssetTypeCode) FROM AssetType")
        last_code = cursor.fetchone()[0]
        
        if last_code and last_code.startswith('AT'):
            current_num = int(last_code.replace('AT', ''))
            new_code = f"AT{current_num + 1:02d}"
        else:
            new_code = "AT01"

        cursor.execute("""
            INSERT INTO AssetType (AssetTypeCode, AssetTypeName, CreatedAt)
            VALUES (?, ?, GETDATE())
        """, (new_code, main_name.strip()))
        
        conn.commit()
        return jsonify({"success": True, "message": f"เพิ่มหมวดหมู่ {new_code} สำเร็จ"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()

# --- 🎯 API: แก้ไขหมวดหมู่หลัก (Update AssetType) ---
@app.route('/api/manage/update-asset-type/<string:code>', methods=['POST'])
@admin_required
def api_update_asset_type(code):
    data = request.json
    new_name = data.get('name')
    
    if not new_name:
        return jsonify({"error": "กรุณาระบุชื่อใหม่"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE AssetType SET AssetTypeName = ?, UpdatedAt = GETDATE() WHERE AssetTypeCode = ?", 
                       (new_name.strip(), code))
        conn.commit()
        return jsonify({"success": True, "message": "อัปเดตหมวดหมู่หลักเรียบร้อยแล้ว"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()

# --- 🎯 API: ลบหมวดหมู่หลัก (และรายการย่อยที่ผูกอยู่) ---
@app.route('/api/manage/delete-asset-type/<string:code>', methods=['POST'])
@admin_required
def api_delete_asset_type(code):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ตรวจสอบพัสดุที่ใช้หมวดนี้
        cursor.execute("""
            SELECT COUNT(*) FROM Devices 
            WHERE Category = (SELECT AssetTypeName FROM AssetType WHERE AssetTypeCode = ?)
        """, (code,))
        
        if cursor.fetchone()[0] > 0:
            return jsonify({"error": "ลบไม่ได้ เนื่องจากมีข้อมูลพัสดุใช้งานหมวดหมู่นี้อยู่"}), 400

        cursor.execute("DELETE FROM AssetSubType WHERE RefAssetTypeCode = ?", (code,))
        cursor.execute("DELETE FROM AssetType WHERE AssetTypeCode = ?", (code,))
        
        conn.commit()
        return jsonify({"success": True, "message": "ลบหมวดหมู่หลักเรียบร้อยแล้ว"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()

# --- 🎯 API: เพิ่มหมวดหมู่ย่อย (AssetSubType) ---
@app.route('/api/manage/save-asset-subtype', methods=['POST'])
@admin_required
def api_save_asset_subtype():
    data = request.json
    main_code = data.get('main_code')
    sub_name = data.get('sub_name')
    
    if not main_code or not sub_name:
        return jsonify({"error": "ข้อมูลไม่ครบถ้วน"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT MAX(AssetSubTypeCode) FROM AssetSubType WHERE RefAssetTypeCode = ? AND AssetSubTypeCode LIKE ?", 
                       (main_code, f"{main_code}%"))
        last_code = cursor.fetchone()[0]
        
        if last_code:
            numeric_part = last_code.replace(main_code, "")
            suffix = int(numeric_part) + 1
            new_sub_code = f"{main_code}{suffix:02d}"
        else:
            new_sub_code = f"{main_code}01"

        cursor.execute("""
            INSERT INTO AssetSubType (AssetSubTypeCode, AssetSubTypeName, RefAssetTypeCode, CreatedAt)
            VALUES (?, ?, ?, GETDATE())
        """, (new_sub_code, sub_name.strip(), main_code))
        
        conn.commit()
        return jsonify({"success": True, "message": "เพิ่มรายการย่อยสำเร็จ"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()

# --- 🎯 API: แก้ไขหมวดหมู่ย่อย (Update AssetSubType) ---
@app.route('/api/manage/update-asset-subtype/<string:code>', methods=['POST'])
@admin_required
def api_update_asset_subtype(code):
    data = request.json
    new_name = data.get('name')
    
    if not new_name:
        return jsonify({"error": "กรุณาระบุชื่อใหม่"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE AssetSubType SET AssetSubTypeName = ?, UpdatedAt = GETDATE() WHERE AssetSubTypeCode = ?", 
                       (new_name.strip(), code))
        conn.commit()
        return jsonify({"success": True, "message": "อัปเดตรายการย่อยเรียบร้อยแล้ว"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()

# --- 🎯 API: ลบหมวดหมู่ย่อย ---
@app.route('/api/manage/delete-asset-subtype/<string:sub_code>', methods=['POST'])
@admin_required
def api_delete_asset_subtype(sub_code):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # ตรวจสอบพัสดุที่ใช้หมวดหมู่ย่อยนี้
        cursor.execute("""
            SELECT COUNT(*) FROM Devices 
            WHERE AssetSubType = (SELECT AssetSubTypeName FROM AssetSubType WHERE AssetSubTypeCode = ?)
        """, (sub_code,))
        if cursor.fetchone()[0] > 0:
            return jsonify({"error": "ไม่สามารถลบได้ เนื่องจากมีพัสดุใช้งานรายการย่อยนี้อยู่"}), 400

        cursor.execute("DELETE FROM AssetSubType WHERE AssetSubTypeCode = ?", (sub_code,))
        conn.commit()
        return jsonify({"success": True, "message": "ลบรายการย่อยสำเร็จ"})
    except Exception as e:
        if conn: conn.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        if conn: conn.close()
# ----------------- run -----------------
if __name__ == '__main__':
    # ตรวจสอบและสร้างโฟลเดอร์ uploads ถ้ายังไม่มี (สำหรับการอัปโหลดรูปภาพ)
    if not os.path.exists(UPLOAD_FOLDER):
        os.makedirs(UPLOAD_FOLDER)
        print(f"Created upload folder: {UPLOAD_FOLDER}")
        
    app.run(debug=True, host='0.0.0.0', port=8000)