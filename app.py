from flask import Flask, render_template, request, jsonify, redirect, url_for, session, Response
from datetime import datetime, timedelta
import pymysql
import csv
import io
import os
import json
import urllib.request
import urllib.error

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'sibu_sports_secure_secret_key')

# Facility basic definitions
facilities = [
    {'id': 1, 'name': 'Badminton A', 'capacity': 15},
    {'id': 2, 'name': 'Badminton B', 'capacity': 15},
    {'id': 3, 'name': 'Badminton C', 'capacity': 15},
    {'id': 4, 'name': 'Basketball', 'capacity': 12}
]

time_slots = ["08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "20:00"]

# Database connection helper function (默认连本地/TiDB 环境变量，自动启用 TLS)
def get_db_connection():
    return pymysql.connect(
        host=os.environ.get('DB_HOST', '127.0.0.1'),
        port=int(os.environ.get('DB_PORT', 4000)),
        user=os.environ.get('DB_USER', 'root'),
        password=os.environ.get('DB_PASSWORD', ''),
        database=os.environ.get('DB_NAME', 'sys'),
        charset='utf8mb4',
        ssl={'ssl': {}},
        cursorclass=pymysql.cursors.DictCursor
    )

def require_admin_json():
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401
    return None

# Helper function to fetch system settings as a dictionary
def get_settings():
    settings_dict = {}
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT setting_key, setting_value FROM settings")
            rows = cursor.fetchall()
            for row in rows:
                settings_dict[row['setting_key']] = row['setting_value']
    except Exception as e:
        print("Error fetching settings:", e)
    finally:
        conn.close()
    return settings_dict

# 读取后台配置的发件邮箱列表与当前激活发件箱
def get_sender_config(settings):
    accounts = []
    try:
        raw = settings.get('sender_accounts', '[]')
        accounts = json.loads(raw) if raw else []
    except Exception:
        accounts = []
    active_email = settings.get('active_sender_email', '')
    active_acc = next((a for a in accounts if a.get('email') == active_email), None)
    if not active_acc and accounts:
        active_acc = accounts[0]
        active_email = active_acc.get('email', '')
    return accounts, active_email, active_acc

# --- 智能预测性维护统计辅助函数（只统计“已过日期 date < today_str”的 booked 记录）---
def get_predictive_maintenance_alerts(cursor, threshold_sessions=50):
    alerts = []
    today_date = datetime.today().date()
    today_str = today_date.strftime('%Y-%m-%d')
    thirty_days_ago = (today_date - timedelta(days=30)).strftime('%Y-%m-%d')

    for f in facilities:
        fac_name = f['name']
        try:
            # 查找该场地最近一次维护日期（仅算已过日期的维护记录）
            cursor.execute(
                "SELECT MAX(date) AS last_maint FROM bookings WHERE facility = %s AND status = 'maintenance' AND date < %s",
                (fac_name, today_str)
            )
            maint_row = cursor.fetchone()
            last_maint = maint_row['last_maint'] if maint_row and maint_row.get('last_maint') else None

            if last_maint:
                cursor.execute(
                    "SELECT COUNT(*) AS cnt FROM bookings WHERE facility = %s AND status = 'booked' AND date < %s AND date > %s",
                    (fac_name, today_str, str(last_maint))
                )
            else:
                cursor.execute(
                    "SELECT COUNT(*) AS cnt FROM bookings WHERE facility = %s AND status = 'booked' AND date < %s",
                    (fac_name, today_str)
                )
            cnt_row = cursor.fetchone()
            sessions_used = int(cnt_row['cnt']) if cnt_row and cnt_row.get('cnt') else 0

            # 计算近 30 天已过日期的使用速率，用于线性预测剩余天数
            cursor.execute(
                "SELECT COUNT(*) AS recent_cnt FROM bookings WHERE facility = %s AND status = 'booked' AND date >= %s AND date < %s",
                (fac_name, thirty_days_ago, today_str)
            )
            recent_row = cursor.fetchone()
            recent_cnt = int(recent_row['recent_cnt']) if recent_row and recent_row.get('recent_cnt') else 0

            hours_used = sessions_used * 2
            threshold_hours = threshold_sessions * 2
            pct = min(100, round((sessions_used / threshold_sessions) * 100)) if threshold_sessions > 0 else 0
            remaining = max(0, threshold_sessions - sessions_used)

            if remaining == 0:
                est_days_text = "Due Now"
            elif recent_cnt > 0:
                daily_rate = recent_cnt / 30.0
                est_days = max(1, round(remaining / daily_rate))
                est_days_text = f"~{est_days} days left"
            else:
                est_days_text = "Low recent usage"

            if sessions_used >= threshold_sessions:
                level = "critical"
                status_label = "Maintenance Due"
                advice = f"Reached {sessions_used}/{threshold_sessions} sessions ({hours_used} hrs). Schedule court inspection & surface maintenance now."
            elif pct >= 80:
                level = "warning"
                status_label = "Approaching Threshold"
                advice = f"At {pct}% capacity ({remaining} sessions left, {est_days_text}). Plan preventive maintenance soon."
            else:
                level = "healthy"
                status_label = "Good Condition"
                advice = f"{remaining} sessions remaining before routine maintenance ({est_days_text})."

            alerts.append({
                'facility': fac_name,
                'sessions_used': sessions_used,
                'threshold_sessions': threshold_sessions,
                'hours_used': hours_used,
                'threshold_hours': threshold_hours,
                'pct': pct,
                'remaining': remaining,
                'last_maint': str(last_maint) if last_maint else 'None recorded',
                'est_days_text': est_days_text,
                'level': level,
                'status_label': status_label,
                'advice': advice
            })
        except Exception as e:
            print(f"Predictive maintenance note for {fac_name}:", e)
            alerts.append({
                'facility': fac_name,
                'sessions_used': 0,
                'threshold_sessions': threshold_sessions,
                'hours_used': 0,
                'threshold_hours': threshold_sessions * 2,
                'pct': 0,
                'remaining': threshold_sessions,
                'last_maint': 'N/A',
                'est_days_text': 'N/A',
                'level': 'healthy',
                'status_label': 'Good Condition',
                'advice': 'Monitoring active court usage.'
            })

    return alerts

# --- 自动化邮件通知辅助函数（通过 Brevo HTTPS API 发送，绕开 Render SMTP 端口限制）---
def send_notification_email(to_email, subject, body_content):
    if not to_email or '@' not in to_email:
        return
    settings = get_settings()
    _, _, active_acc = get_sender_config(settings)

    api_key = os.environ.get('BREVO_API_KEY', '').strip()
    sender_email = (
        os.environ.get('BREVO_SENDER_EMAIL', '').strip()
        or (active_acc.get('email', '').strip() if active_acc else '')
        or settings.get('notification_email', '').strip()
        or 'chiajongjin@gmail.com'
    )
    sender_name = (
        (active_acc.get('label', '').strip() if active_acc else '')
        or settings.get('centre_name', '').strip()
        or 'MY Centre Sibu'
    )

    if not api_key:
        print(f"[Email System Simulated - BREVO_API_KEY missing] To {to_email}: {subject}")
        return

    payload = {
        "sender": {
            "name": sender_name,
            "email": sender_email
        },
        "to": [
            {
                "email": to_email
            }
        ],
        "subject": subject,
        "textContent": body_content
    }

    req = urllib.request.Request(
        url="https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp_body = resp.read().decode("utf-8", errors="ignore")
            print(f"[Real Email Sent via Brevo] From {sender_email} -> To {to_email}: {subject} | {resp_body}")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        print(f"Email dispatch note (HTTP {e.code}): {err_body}")
    except Exception as e:
        print("Email dispatch note:", e)

@app.route('/')
def index():
    settings = get_settings()
    return render_template('index.html', facilities=facilities, time_slots=time_slots, settings=settings)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        
        conn = get_db_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM admins WHERE email = %s AND password = %s", (email, password))
                admin = cursor.fetchone()
                
                if admin:
                    session['logged_in'] = True  
                    session['admin_email'] = admin['email']
                    session['admin_name'] = admin['name']
                    return redirect(url_for('admin'))
                else:
                    return render_template('login.html', error="Invalid admin email or password!")
        finally:
            conn.close()
            
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/admin')
def admin():
    if not session.get('logged_in'):
        return redirect(url_for('login'))

    conn = get_db_connection()
    booking_list = []
    blocked_list = []
    member_list = []
    admin_list = []
    total_bookings = 0
    facility_stats = []
    time_stats = []
    maintenance_alerts = []
    settings = get_settings()
    sender_accounts, active_sender_email, _ = get_sender_config(settings)

    try:
        with conn.cursor() as cursor:
            # 1. Fetch all bookings for management table
            cursor.execute("SELECT id, date, facility, time_slot, name, phone, status FROM bookings ORDER BY created_at DESC")
            rows = cursor.fetchall()
            for row in rows:
                key = f"{row['date']}_{row['facility']}_{row['time_slot']}"
                
                # 安全自动计算价格展示：工作日 RM20，周末 RM30
                try:
                    d_obj = datetime.strptime(str(row['date']), '%Y-%m-%d')
                    is_weekend = d_obj.weekday() >= 5
                    p_val = 30.00 if is_weekend else 20.00
                except:
                    p_val = 20.00

                booking_list.append({
                    'id': row['id'],
                    'key': key,
                    'date': str(row['date']),
                    'facility': row['facility'],
                    'time_slot': row['time_slot'],
                    'name': row['name'],
                    'phone': row['phone'],
                    'status': row['status'],
                    'price': f"RM {p_val:.2f}"
                })

            # 1b. Fetch active maintenance blocks for Court Blocking card list
            cursor.execute("""
                SELECT id, date, facility, time_slot, name, created_at
                FROM bookings
                WHERE status = 'maintenance'
                ORDER BY date ASC, time_slot ASC, facility ASC
            """)
            block_rows = cursor.fetchall()
            for b in block_rows:
                blocked_list.append({
                    'id': b['id'],
                    'date': str(b['date']),
                    'facility': b['facility'],
                    'time_slot': b['time_slot'],
                    'reason': b['name'] or 'Maintenance',
                    'created_at': str(b['created_at'])
                })
            
            # 2. Get total bookings count for Usage Analysis (only booked)
            cursor.execute("SELECT COUNT(*) AS total FROM bookings WHERE status = 'booked'")
            total_result = cursor.fetchone()
            total_bookings = total_result['total'] if total_result else 0

            # 3. 按月份和场地分组统计 (only booked)
            cursor.execute("""
                SELECT DATE_FORMAT(date, '%Y-%m') AS month, facility, COUNT(*) AS count 
                FROM bookings 
                WHERE status = 'booked'
                GROUP BY month, facility 
                ORDER BY month ASC
            """)
            facility_stats = cursor.fetchall()

            # 4. Get booking stats grouped by time slot
            cursor.execute("SELECT time_slot, COUNT(*) AS count FROM bookings GROUP BY time_slot")
            time_stats = cursor.fetchall()

            # 5. Fetch all members from database for Member List
            cursor.execute("SELECT id, name, email, phone, created_at FROM members ORDER BY created_at DESC")
            member_rows = cursor.fetchall()
            for row in member_rows:
                created = row['created_at']
                if isinstance(created, datetime):
                    created = (created + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
                member_list.append({
                    'id': row['id'],
                    'name': row['name'],
                    'email': row['email'],
                    'phone': row['phone'],
                    'created_at': str(created)
                })

            # 6. 获取所有管理员列表
            cursor.execute("SELECT id, name, email, created_at FROM admins ORDER BY created_at DESC")
            admin_rows = cursor.fetchall()
            for row in admin_rows:
                admin_list.append({
                    'id': row['id'],
                    'name': row['name'],
                    'email': row['email'],
                    'created_at': str(row['created_at'])
                })

            # 7. 智能预测性维护分析（只读统计，不影响原功能）
            try:
                threshold_val = int(settings.get('maintenance_threshold', 50))
            except Exception:
                threshold_val = 50
            maintenance_alerts = get_predictive_maintenance_alerts(cursor, threshold_sessions=threshold_val)

    finally:
        conn.close()

    return render_template(
        'admin.html', 
        bookings=booking_list,
        blocked_slots=blocked_list,
        members=member_list,
        admins=admin_list,
        total_bookings=total_bookings,
        facility_stats=facility_stats,
        time_stats=time_stats,
        maintenance_alerts=maintenance_alerts,
        settings=settings,
        sender_accounts=sender_accounts,
        active_sender_email=active_sender_email,
        current_admin=session.get('admin_name')
    )

@app.route('/api/admin/action', methods=['POST'])
def admin_action():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    key = data.get('key')
    action = data.get('action')
    booking_id = data.get('id')
    reason = (data.get('reason') or '').strip()

    parts = key.split('_') if key and '_' in key else []
    if booking_id or len(parts) == 3:
        date = parts[0] if len(parts) == 3 else ''
        facility = parts[1] if len(parts) == 3 else ''
        time_slot = parts[2] if len(parts) == 3 else ''
        conn = get_db_connection()
        try:
            with conn.cursor() as cursor:
                if action == 'approve':
                    if booking_id:
                        cursor.execute("SELECT id, name, email, status, date, facility, time_slot FROM bookings WHERE id = %s LIMIT 1", (booking_id,))
                        rec = cursor.fetchone()
                        if not rec:
                            return jsonify({'success': False, 'message': 'Booking not found'}), 404
                        r_date = str(rec.get('date') or date)
                        r_fac = rec.get('facility') or facility
                        r_slot = rec.get('time_slot') or time_slot
                        target_email = (rec.get('email') or '').strip()

                        if rec.get('status') == 'cancel_pending':
                            cursor.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))
                            conn.commit()
                            if target_email and '@' in target_email:
                                send_notification_email(
                                    target_email,
                                    "Booking Cancellation Approved - MY Centre Sibu",
                                    f"Hello {rec.get('name') or 'Customer'}, your cancellation request for {r_fac} on {r_date} at {r_slot} has been approved."
                                )
                            return jsonify({'success': True})

                        cursor.execute("UPDATE bookings SET status = 'booked' WHERE id = %s", (booking_id,))
                        conn.commit()
                    else:
                        cursor.execute(
                            "SELECT id, name, email, status, date, facility, time_slot FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s LIMIT 1",
                            (date, facility, time_slot)
                        )
                        rec = cursor.fetchone()
                        if not rec:
                            return jsonify({'success': False, 'message': 'Booking not found'}), 404
                        r_date = str(rec.get('date') or date)
                        r_fac = rec.get('facility') or facility
                        r_slot = rec.get('time_slot') or time_slot
                        target_email = (rec.get('email') or '').strip()

                        if rec.get('status') == 'cancel_pending':
                            cursor.execute("DELETE FROM bookings WHERE id = %s", (rec['id'],))
                            conn.commit()
                            if target_email and '@' in target_email:
                                send_notification_email(
                                    target_email,
                                    "Booking Cancellation Approved - MY Centre Sibu",
                                    f"Hello {rec.get('name') or 'Customer'}, your cancellation request for {r_fac} on {r_date} at {r_slot} has been approved."
                                )
                            return jsonify({'success': True})

                        cursor.execute(
                            "UPDATE bookings SET status = 'booked' WHERE date = %s AND facility = %s AND time_slot = %s",
                            (date, facility, time_slot)
                        )
                        conn.commit()

                    if target_email and '@' in target_email:
                        send_notification_email(target_email, "Booking Confirmed - MY Centre Sibu", f"Your booking for {r_fac} on {r_date} at {r_slot} has been approved.")
                    return jsonify({'success': True})

                elif action == 'reject':
                    if booking_id:
                        cursor.execute("SELECT id, name, email, status, date, facility, time_slot FROM bookings WHERE id = %s LIMIT 1", (booking_id,))
                        rec = cursor.fetchone()
                        if not rec:
                            return jsonify({'success': False, 'message': 'Booking not found'}), 404
                        cust_name = rec.get('name') or 'Customer'
                        r_date = str(rec.get('date') or date)
                        r_fac = rec.get('facility') or facility
                        r_slot = rec.get('time_slot') or time_slot
                        reason_line = f"\nReason: {reason}" if reason else ""

                        if rec.get('status') == 'cancel_pending':
                            cursor.execute("UPDATE bookings SET status = 'booked' WHERE id = %s", (booking_id,))
                            conn.commit()
                            if rec.get('email') and '@' in rec['email']:
                                body = (
                                    f"Hello {cust_name},\n\n"
                                    f"Your cancellation request for {r_fac} on {r_date} at {r_slot} has been rejected.{reason_line}\n\n"
                                    f"Your booking remains confirmed."
                                )
                                send_notification_email(rec['email'].strip(), "Cancellation Request Rejected - MY Centre Sibu", body)
                            return jsonify({'success': True})

                        if rec.get('status') == 'pending' and rec.get('email') and '@' in rec['email']:
                            body = (
                                f"Hello {cust_name},\n\n"
                                f"Your booking request for {r_fac} on {r_date} at {r_slot} has been rejected.{reason_line}\n\n"
                                f"Please feel free to book another available slot on MY Centre Sibu."
                            )
                            send_notification_email(rec['email'].strip(), "Booking Rejected - MY Centre Sibu", body)
                        cursor.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))
                    else:
                        cursor.execute(
                            "SELECT id, name, email, status, date, facility, time_slot FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s LIMIT 1",
                            (date, facility, time_slot)
                        )
                        rec = cursor.fetchone()
                        if rec and rec.get('status') == 'cancel_pending':
                            cursor.execute("UPDATE bookings SET status = 'booked' WHERE id = %s", (rec['id'],))
                            conn.commit()
                            if rec.get('email') and '@' in rec['email']:
                                cust_name = rec.get('name') or 'Customer'
                                r_date = str(rec.get('date') or date)
                                r_fac = rec.get('facility') or facility
                                r_slot = rec.get('time_slot') or time_slot
                                reason_line = f"\nReason: {reason}" if reason else ""
                                body = (
                                    f"Hello {cust_name},\n\n"
                                    f"Your cancellation request for {r_fac} on {r_date} at {r_slot} has been rejected.{reason_line}\n\n"
                                    f"Your booking remains confirmed."
                                )
                                send_notification_email(rec['email'].strip(), "Cancellation Request Rejected - MY Centre Sibu", body)
                            return jsonify({'success': True})

                        try:
                            if rec and rec.get('status') == 'pending' and rec.get('email') and '@' in rec['email']:
                                cust_name = rec.get('name') or 'Customer'
                                r_date = str(rec.get('date') or date)
                                r_fac = rec.get('facility') or facility
                                r_slot = rec.get('time_slot') or time_slot
                                reason_line = f"\nReason: {reason}" if reason else ""
                                body = (
                                    f"Hello {cust_name},\n\n"
                                    f"Your booking request for {r_fac} on {r_date} at {r_slot} has been rejected.{reason_line}\n\n"
                                    f"Please feel free to book another available slot on MY Centre Sibu."
                                )
                                send_notification_email(rec['email'].strip(), "Booking Rejected - MY Centre Sibu", body)
                        except Exception as e:
                            print("Reject email note:", e)
                        cursor.execute(
                            "DELETE FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s",
                            (date, facility, time_slot)
                        )
                    conn.commit()
                    return jsonify({'success': True})

                elif action == 'delete':
                    if booking_id:
                        cursor.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))
                    else:
                        cursor.execute(
                            "DELETE FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s",
                            (date, facility, time_slot)
                        )
                    conn.commit()
                    return jsonify({'success': True})
        finally:
            conn.close()
            
    return jsonify({'success': False, 'message': 'Booking not found'}), 404

# --- 新增：管理员移动/改期已批准预订 API ---
@app.route('/api/admin/move', methods=['POST'])
def admin_move_booking():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    booking_id = data.get('id')
    new_date = (data.get('date') or '').strip()
    new_facility = (data.get('facility') or '').strip()
    new_time_slot = (data.get('time_slot') or '').strip()

    if not all([booking_id, new_date, new_facility, new_time_slot]):
        return jsonify({'success': False, 'message': 'Booking ID, date, facility and time slot are required!'}), 400

    today_str = datetime.today().strftime('%Y-%m-%d')
    if new_date < today_str:
        return jsonify({'success': False, 'message': 'Cannot move booking to a past date!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            try:
                cursor.execute(
                    "SELECT id, name, email, date, facility, time_slot, status FROM bookings WHERE id = %s LIMIT 1",
                    (booking_id,)
                )
                rec = cursor.fetchone()
            except Exception:
                cursor.execute(
                    "SELECT id, name, date, facility, time_slot, status FROM bookings WHERE id = %s LIMIT 1",
                    (booking_id,)
                )
                rec = cursor.fetchone()

            if not rec:
                return jsonify({'success': False, 'message': 'Booking not found'}), 404

            if rec.get('status') != 'booked':
                return jsonify({'success': False, 'message': 'Only booked reservations can be moved!'}), 400

            old_date = str(rec.get('date'))
            old_facility = rec.get('facility')
            old_slot = rec.get('time_slot')

            if old_date == new_date and old_facility == new_facility and old_slot == new_time_slot:
                return jsonify({'success': False, 'message': 'Target slot is the same as the current slot!'}), 400

            cursor.execute(
                """
                SELECT id, status FROM bookings
                WHERE date = %s AND facility = %s AND time_slot = %s
                  AND status IN ('booked', 'pending', 'cancel_pending', 'maintenance')
                  AND id != %s
                LIMIT 1
                """,
                (new_date, new_facility, new_time_slot, booking_id)
            )
            conflict = cursor.fetchone()
            if conflict:
                return jsonify({'success': False, 'message': 'Target slot is already occupied or blocked!'}), 409

            cursor.execute(
                "UPDATE bookings SET date = %s, facility = %s, time_slot = %s WHERE id = %s",
                (new_date, new_facility, new_time_slot, booking_id)
            )
            conn.commit()

            target_email = (rec.get('email') or '').strip() if isinstance(rec, dict) else ''
            if target_email and '@' in target_email:
                send_notification_email(
                    target_email,
                    "Booking Rescheduled - MY Centre Sibu",
                    f"Hello {rec.get('name') or 'Customer'}, your booking has been moved from {old_facility} ({old_date} {old_slot}) to {new_facility} ({new_date} {new_time_slot})."
                )

            return jsonify({'success': True, 'message': 'Booking moved successfully!'})
    finally:
        conn.close()

# --- 【Future Work 1】管理员场地封锁/维护 API ---
@app.route('/api/admin/block', methods=['POST'])
def admin_block_slot():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    date = data.get('date')
    facility = data.get('facility')
    time_slot = data.get('time_slot')
    reason = data.get('reason', 'Maintenance')

    if not all([date, facility, time_slot]):
        return jsonify({'success': False, 'message': 'Date, facility and time slot are required!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, status FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s",
                (date, facility, time_slot)
            )
            existing = cursor.fetchone()
            
            if existing:
                if existing['status'] == 'maintenance':
                    cursor.execute("DELETE FROM bookings WHERE id = %s", (existing['id'],))
                    conn.commit()
                    return jsonify({'success': True, 'action': 'unblocked', 'message': 'Slot unblocked successfully!'})
                else:
                    return jsonify({'success': False, 'message': 'Slot is already booked or pending!'}), 409
            else:
                cursor.execute(
                    "INSERT INTO bookings (date, facility, time_slot, name, phone, status, created_at) VALUES (%s, %s, %s, %s, 'N/A', 'maintenance', NOW())",
                    (date, facility, time_slot, reason)
                )
                conn.commit()
                return jsonify({'success': True, 'action': 'blocked', 'message': 'Slot successfully blocked for maintenance/holiday!'})
    finally:
        conn.close()

# --- 【Future Work 3】数据导出报表 API (CSV) ---
@app.route('/api/admin/export/csv', methods=['GET'])
def export_csv():
    if not session.get('logged_in'):
        return redirect(url_for('login'))

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT date, facility, time_slot, name, phone, status, created_at FROM bookings ORDER BY created_at DESC")
            rows = cursor.fetchall()
            
            output = io.StringIO()
            output.write('\ufeff')
            writer = csv.writer(output)
            writer.writerow(['Date', 'Facility', 'Time Slot', 'Customer Name', 'Phone', 'Status', 'Created At'])
            
            for r in rows:
                created = r['created_at']
                if isinstance(created, datetime):
                    created = (created + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
                writer.writerow([r['date'], r['facility'], r['time_slot'], r['name'], r['phone'], r['status'], created])
            
            response = Response(output.getvalue(), mimetype='text/csv')
            response.headers["Content-Disposition"] = "attachment; filename=booking_reports.csv"
            return response
    finally:
        conn.close()

# --- 会员管理 API ---
@app.route('/api/member/add', methods=['POST'])
def add_member():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    name = data.get('name')
    email = data.get('email')
    phone = data.get('phone')

    if not name or not phone:
        return jsonify({'success': False, 'message': 'Name and phone are required!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO members (name, email, phone, created_at) VALUES (%s, %s, %s, NOW())",
                (name, email, phone)
            )
            conn.commit()
    finally:
        conn.close()
    return jsonify({'success': True})

@app.route('/api/member/delete', methods=['POST'])
def delete_member():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    member_id = data.get('id')

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM members WHERE id = %s", (member_id,))
            conn.commit()
    finally:
        conn.close()
    return jsonify({'success': True})

# --- 添加新管理员 API ---
@app.route('/api/admin/add', methods=['POST'])
def add_admin():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    name = data.get('name')
    email = data.get('email')
    password = data.get('password')

    if not name or not email or not password:
        return jsonify({'success': False, 'message': 'All fields are required!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO admins (name, email, password, created_at) VALUES (%s, %s, %s, NOW())",
                (name, email, password)
            )
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': 'Email might already exist!'}), 400
    finally:
        conn.close()

# --- 系统设置更新 API ---
@app.route('/api/settings/update', methods=['POST'])
def update_settings():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            for key, value in data.items():
                cursor.execute(
                    "INSERT INTO settings (setting_key, setting_value) VALUES (%s, %s) ON DUPLICATE KEY UPDATE setting_value = %s",
                    (key, value, value)
                )
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        conn.close()

# --- 发件邮箱管理 API（添加 / 设为当前启用 / 删除）---
@app.route('/api/settings/sender', methods=['POST'])
def manage_sender_email():
    auth_err = require_admin_json()
    if auth_err:
        return auth_err

    data = request.json or {}
    action = data.get('action')
    settings = get_settings()
    accounts, active_email, _ = get_sender_config(settings)

    if action == 'add':
        label = (data.get('label') or 'Sender').strip()
        email = (data.get('email') or '').strip()
        app_password = (data.get('app_password') or '').replace(' ', '')
        if not email or not app_password:
            return jsonify({'success': False, 'message': 'Email and App Password are required!'}), 400
        accounts = [a for a in accounts if a.get('email') != email]
        accounts.append({'label': label, 'email': email, 'app_password': app_password})
        active_email = email
    elif action == 'activate':
        email = (data.get('email') or '').strip()
        if any(a.get('email') == email for a in accounts):
            active_email = email
    elif action == 'delete':
        email = (data.get('email') or '').strip()
        accounts = [a for a in accounts if a.get('email') != email]
        if active_email == email:
            active_email = accounts[0]['email'] if accounts else ''

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO settings (setting_key, setting_value) VALUES ('sender_accounts', %s) ON DUPLICATE KEY UPDATE setting_value = %s",
                (json.dumps(accounts), json.dumps(accounts))
            )
            cursor.execute(
                "INSERT INTO settings (setting_key, setting_value) VALUES ('active_sender_email', %s) ON DUPLICATE KEY UPDATE setting_value = %s",
                (active_email, active_email)
            )
            if active_email:
                cursor.execute(
                    "INSERT INTO settings (setting_key, setting_value) VALUES ('notification_email', %s) ON DUPLICATE KEY UPDATE setting_value = %s",
                    (active_email, active_email)
                )
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    finally:
        conn.close()

@app.route('/api/grid', methods=['GET'])
def get_grid_data():
    date = request.args.get('date', datetime.today().strftime('%Y-%m-%d'))
    grid_matrix = {}
    for slot in time_slots:
        grid_matrix[slot] = {}
        for f in facilities:
            grid_matrix[slot][f['name']] = 'available'

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT facility, time_slot, status FROM bookings WHERE date = %s", (date,))
            rows = cursor.fetchall()
            for row in rows:
                slot = row['time_slot']
                facility_name = row['facility']
                status = row['status']
                if slot in grid_matrix and facility_name in grid_matrix[slot]:
                    grid_matrix[slot][facility_name] = status
    finally:
        conn.close()

    return jsonify({'date': date, 'grid': grid_matrix})

# --- 新增：顾客自助查询预订状态 API ---
@app.route('/api/booking/status', methods=['GET'])
def check_booking_status():
    contact = (request.args.get('contact') or '').strip()
    date = (request.args.get('date') or '').strip()

    if not contact:
        return jsonify({'success': False, 'message': 'Phone or email is required'}), 400

    conn = get_db_connection()
    results = []
    try:
        with conn.cursor() as cursor:
            if date:
                try:
                    cursor.execute(
                        """
                        SELECT date, facility, time_slot, status
                        FROM bookings
                        WHERE date = %s AND (phone = %s OR LOWER(email) = LOWER(%s))
                        ORDER BY time_slot ASC
                        """,
                        (date, contact, contact)
                    )
                except Exception:
                    cursor.execute(
                        """
                        SELECT date, facility, time_slot, status
                        FROM bookings
                        WHERE date = %s AND phone = %s
                        ORDER BY time_slot ASC
                        """,
                        (date, contact)
                    )
            else:
                try:
                    cursor.execute(
                        """
                        SELECT date, facility, time_slot, status
                        FROM bookings
                        WHERE phone = %s OR LOWER(email) = LOWER(%s)
                        ORDER BY date DESC, time_slot ASC
                        """,
                        (contact, contact)
                    )
                except Exception:
                    cursor.execute(
                        """
                        SELECT date, facility, time_slot, status
                        FROM bookings
                        WHERE phone = %s
                        ORDER BY date DESC, time_slot ASC
                        """,
                        (contact,)
                    )
            rows = cursor.fetchall()
            for r in rows:
                results.append({
                    'date': str(r['date']),
                    'facility': r['facility'],
                    'time_slot': r['time_slot'],
                    'status': r['status']
                })
    finally:
        conn.close()

    return jsonify({'success': True, 'bookings': results})

# --- 新增：顾客申请取消预订 API（需 Admin 审批）---
@app.route('/api/booking/cancel', methods=['POST'])
def request_cancel_booking():
    data = request.json or {}
    date = (data.get('date') or '').strip()
    facility = (data.get('facility') or '').strip()
    time_slot = (data.get('time_slot') or '').strip()
    contact = (data.get('contact') or '').strip()

    if not all([date, facility, time_slot]):
        return jsonify({'success': False, 'message': 'Date, facility and time slot are required!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            if contact:
                try:
                    cursor.execute(
                        """
                        SELECT id, status FROM bookings
                        WHERE date = %s AND facility = %s AND time_slot = %s
                          AND (phone = %s OR LOWER(email) = LOWER(%s))
                        LIMIT 1
                        """,
                        (date, facility, time_slot, contact, contact)
                    )
                except Exception:
                    cursor.execute(
                        """
                        SELECT id, status FROM bookings
                        WHERE date = %s AND facility = %s AND time_slot = %s
                          AND phone = %s
                        LIMIT 1
                        """,
                        (date, facility, time_slot, contact)
                    )
            else:
                cursor.execute(
                    """
                    SELECT id, status FROM bookings
                    WHERE date = %s AND facility = %s AND time_slot = %s
                    LIMIT 1
                    """,
                    (date, facility, time_slot)
                )

            rec = cursor.fetchone()
            if not rec:
                return jsonify({'success': False, 'message': 'Booking not found'}), 404
            if rec.get('status') == 'cancel_pending':
                return jsonify({'success': False, 'message': 'Cancellation request is already pending approval'}), 400
            if rec.get('status') not in ['booked', 'pending']:
                return jsonify({'success': False, 'message': 'This booking cannot be cancelled'}), 400

            cursor.execute("UPDATE bookings SET status = 'cancel_pending' WHERE id = %s", (rec['id'],))
            conn.commit()
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/book', methods=['POST'])
def book_slot():
    data = request.json or {}
    date = (data.get('date') or '').strip()
    facility = (data.get('facility') or '').strip()
    time_slot = (data.get('time_slot') or '').strip()
    name = (data.get('name') or '').strip()
    phone = (data.get('phone') or '').strip()
    email = (data.get('email') or '').strip()

    if not all([date, facility, time_slot, name, phone]):
        return jsonify({'success': False, 'message': 'All fields are required!'}), 400

    today_str = datetime.today().strftime('%Y-%m-%d')
    if date < today_str:
        return jsonify({'success': False, 'message': 'Cannot book past dates!'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status FROM bookings WHERE date = %s AND facility = %s AND time_slot = %s",
                (date, facility, time_slot)
            )
            existing = cursor.fetchone()
            if existing and existing['status'] in ['booked', 'pending', 'cancel_pending', 'maintenance']:
                return jsonify({'success': False, 'message': 'Slot is no longer available!'}), 409

            try:
                cursor.execute(
                    "INSERT INTO bookings (date, facility, time_slot, name, email, phone, status, created_at) VALUES (%s, %s, %s, %s, %s, %s, 'pending', NOW())",
                    (date, facility, time_slot, name, email or None, phone)
                )
            except Exception:
                cursor.execute(
                    "INSERT INTO bookings (date, facility, time_slot, name, phone, status, created_at) VALUES (%s, %s, %s, %s, %s, 'pending', NOW())",
                    (date, facility, time_slot, name, phone)
                )
            conn.commit()
            
            # 异步触发预订成功通知邮件
            target_recipient = email if email else "customer@mycentresibu.com"
            send_notification_email(target_recipient, "Booking Pending Approval - MY Centre Sibu", f"Hello {name}, your booking request for {facility} on {date} at {time_slot} is pending admin approval.")
    finally:
        conn.close()

    return jsonify({'success': True, 'message': 'Booking request submitted successfully!'})

if __name__ == '__main__':
    app.run(debug=True)
