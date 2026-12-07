import os
import pymysql

db_host = os.environ.get('DB_HOST', '127.0.0.1')
db_port = int(os.environ.get('DB_PORT', 4000))
db_user = os.environ.get('DB_USER', 'root')
db_password = os.environ.get('DB_PASSWORD', '')
db_name = os.environ.get('DB_NAME', 'test')

# 连接 MySQL / TiDB Cloud（自动启用 TLS，先不指定具体数据库，以便尝试自动创建库）
conn = pymysql.connect(
    host=db_host,
    port=db_port,
    user=db_user,
    password=db_password,
    charset='utf8mb4',
    ssl={'ssl': {}},
    cursorclass=pymysql.cursors.DictCursor
)

try:
    try:
        with conn.cursor() as cursor:
            # 1. 尝试自动创建数据库（若无权限或库已存在，则跳过并直接使用现有库）
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            print(f"Database '{db_name}' checked/created successfully.")
    except pymysql.err.OperationalError as e:
        print(f"Skip CREATE DATABASE for '{db_name}' ({e}), using existing database.")

    # 2. 切换到该数据库
    conn.select_db(db_name)

    with conn.cursor() as cursor:
        # 3. bookings 表（预订表，含 email 字段）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS bookings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                date DATE NOT NULL,
                facility VARCHAR(50) NOT NULL,
                time_slot VARCHAR(20) NOT NULL,
                name VARCHAR(100) NOT NULL,
                email VARCHAR(120) DEFAULT NULL,
                phone VARCHAR(20) NOT NULL,
                status VARCHAR(20) DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 若旧环境 bookings 表已存在但缺少 email 列，则自动补齐
        cursor.execute("SHOW COLUMNS FROM bookings LIKE 'email'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE bookings ADD COLUMN email VARCHAR(120) DEFAULT NULL AFTER phone")
            print("Column 'email' added to existing 'bookings' table.")

        # 4. members 表（会员表）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS members (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                email VARCHAR(100),
                phone VARCHAR(20) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 5. settings 表（系统设置键值对表）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                setting_key VARCHAR(50) UNIQUE NOT NULL,
                setting_value TEXT
            )
        """)

        # 6. admins 表（管理员表 - 用于后台安全登录与账号管理）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(50) NOT NULL,
                email VARCHAR(100) UNIQUE NOT NULL,
                password VARCHAR(255) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 7. 初始化默认系统设置
        default_settings = [
            ('centre_name', 'MY Centre Sibu (HQ)'),
            ('opening_time', '08:00 AM'),
            ('closing_time', '10:00 PM'),
            ('notification_email', 'admin@mycentresibu.com'),
            ('grace_period', '15 mins')
        ]
        for key, val in default_settings:
            cursor.execute("""
                INSERT INTO settings (setting_key, setting_value) 
                VALUES (%s, %s) 
                ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)
            """, (key, val))

        # 8. 初始化默认超级管理员账号 (Email: admin@mycentresibu.com / Password: 123456)
        cursor.execute("""
            INSERT INTO admins (name, email, password) 
            VALUES ('Super Admin', 'admin@mycentresibu.com', '123456')
            ON DUPLICATE KEY UPDATE name = name
        """)

    conn.commit()
    print("All tables (bookings, members, settings, admins) and default data initialized successfully!")
finally:
    conn.close()