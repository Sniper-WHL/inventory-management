"""Server-side accounts, sessions and authorization for the LAN application."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

ROLES={'admin':'管理员','operator':'库存操作员','viewer':'只读查看员'}
PERMISSIONS={
    'admin':{'read','write','export','import','product_actions','users','backup'},
    'operator':{'read','write'},
    'viewer':{'read'},
}
HASHER=PasswordHasher()
DUMMY_HASH=HASHER.hash(secrets.token_urlsafe(32))
IDLE_SECONDS=30*60
SESSION_SECONDS=8*60*60


class AccessError(Exception):
    def __init__(self,message,status=403):
        super().__init__(message)
        self.status=status


def password_valid(password):
    if not isinstance(password,str) or not 6<=len(password)<=128:
        raise ValueError('密码需为 6～128 个字符。')
    if password.isspace():raise ValueError('密码不能全部为空格。')
    return password


def username_valid(username):
    username=str(username or '').strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{2,31}',username):
        raise ValueError('账号需为 3～32 位英文字母、数字、下划线、点或短横线。')
    return username


def digest(token):return hashlib.sha256(token.encode('utf-8')).hexdigest()


def install_tables(con):
    # Separate tables avoid putting request receipts into the business meta table.
    con.executescript('''
    CREATE TABLE IF NOT EXISTS lan_users(
      id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
      password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','operator','viewer')),
      active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0,
      created_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS lan_sessions(
      token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES lan_users(id),
      csrf TEXT NOT NULL, expires REAL NOT NULL, absolute_expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS lan_attempts(key TEXT PRIMARY KEY, count INTEGER NOT NULL, expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS lan_audit(
      id INTEGER PRIMARY KEY, time TEXT NOT NULL, actor TEXT NOT NULL,
      action TEXT NOT NULL, detail TEXT NOT NULL, address TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS lan_requests(
      user_id INTEGER NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
      response TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(user_id,request_id));
    ''')


def public_user(row):
    return {k:row[k] for k in ('id','username','display_name','role','active','must_change')}


def operator_name(user):return f"{user['display_name']} ({user['username']})"


def reserve_existing_account_ids(con):
    # Keep IDs reserved after deletion so stale forms and import ownership can
    # never refer to a newly registered account. execute preserves transactions.
    con.execute('CREATE TABLE IF NOT EXISTS lan_account_ids(id INTEGER PRIMARY KEY AUTOINCREMENT)')
    con.execute('INSERT OR IGNORE INTO lan_account_ids(id) SELECT id FROM lan_users')


def audit(con,user,action,detail='',address=''):
    con.execute('INSERT INTO lan_audit(time,actor,action,detail,address) VALUES(?,?,?,?,?)',
                (time.strftime('%Y-%m-%d %H:%M:%S'),operator_name(user) if isinstance(user,dict) else str(user),
                 action,str(detail)[:1000],address))


def create_user(con,username,display_name,password,role,must_change=True):
    username=username_valid(username)
    if role not in ROLES:raise ValueError('请选择有效角色。')
    display_name=str(display_name or '').strip()
    if not display_name or len(display_name)>60:raise ValueError('姓名需为 1～60 个字符。')
    hashed=HASHER.hash(password_valid(password))
    reserve_existing_account_ids(con)
    user_id=con.execute('INSERT INTO lan_account_ids DEFAULT VALUES').lastrowid
    try:
        con.execute('INSERT INTO lan_users(id,username,display_name,password_hash,role,must_change,created_at) VALUES(?,?,?,?,?,?,?)',
                    (user_id,username,display_name,hashed,role,int(must_change),time.time()))
    except sqlite3.IntegrityError as exc:raise ValueError('该账号已存在。') from exc
    return user_id


def verify_password(row,password):
    if not isinstance(password,str) or len(password)>128:return False
    try:return HASHER.verify(row['password_hash'] if row else DUMMY_HASH,password)
    except VerificationError:return False


def registration_attempt(con,address):
    """Count anonymous registration attempts independently of the user transaction."""
    now=time.time();key='register-ip:'+address
    con.execute('DELETE FROM lan_attempts WHERE expires<?',(now,))
    row=con.execute('SELECT count FROM lan_attempts WHERE key=?',(key,)).fetchone()
    if row and row[0]>=60:raise AccessError('注册尝试次数过多，请一分钟后再试。',429)
    con.execute('INSERT INTO lan_attempts(key,count,expires) VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1',
                (key,now+60))


def login(con,username,password,address):
    name=str(username or '').strip().lower()[:128]
    now=time.time()
    con.execute('DELETE FROM lan_attempts WHERE expires<?',(now,))
    con.execute('DELETE FROM lan_sessions WHERE expires<? OR absolute_expires<?',(now,now))
    keys=[('ip:'+address,60,60),('name:'+digest(name),6,300)]
    for key,limit,period in keys:
        row=con.execute('SELECT count FROM lan_attempts WHERE key=?',(key,)).fetchone()
        if row and row[0]>=limit:raise AccessError('尝试次数过多，请稍后再试。',429)
    # Count attempts even when a valid user is supplied, so a valid account
    # cannot be used to reset the address limit while guessing other passwords.
    for key,limit,period in keys:
        con.execute('INSERT INTO lan_attempts(key,count,expires) VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1',
                    (key,now+period))
    row=con.execute('SELECT * FROM lan_users WHERE username=?',(name,)).fetchone()
    valid=verify_password(row,password)
    if not valid or row is None or not row['active']:
        audit(con,name,'登录失败','',address)
        raise AccessError('账号或密码不正确，或账号已停用。',401)
    if HASHER.check_needs_rehash(row['password_hash']):
        con.execute('UPDATE lan_users SET password_hash=? WHERE id=?',(HASHER.hash(password),row['id']))
    con.execute('DELETE FROM lan_attempts WHERE key=?',('name:'+digest(name),))
    token=secrets.token_urlsafe(48);csrf=secrets.token_urlsafe(32)
    con.execute('INSERT INTO lan_sessions VALUES(?,?,?,?,?)',
                (digest(token),row['id'],csrf,now+IDLE_SECONDS,now+SESSION_SECONDS))
    user=public_user(row);audit(con,user,'登录成功','',address)
    return token,csrf,user


def session_user(con,token,*,touch=True):
    if not token or len(token)>200:raise AccessError('请先登录。',401)
    now=time.time()
    row=con.execute('''SELECT u.*,s.csrf,s.absolute_expires FROM lan_sessions s
        JOIN lan_users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>? AND s.absolute_expires>? AND u.active=1''',
        (digest(token),now,now)).fetchone()
    if row is None:raise AccessError('登录已失效，请重新登录。',401)
    if touch:
        con.execute('UPDATE lan_sessions SET expires=? WHERE token_hash=?',
                    (min(now+IDLE_SECONDS,row['absolute_expires']),digest(token)))
    return public_user(row),row['csrf']


def authorize(user,permission):
    if user['must_change']:raise AccessError('请先修改初始密码。',428)
    if permission not in PERMISSIONS.get(user['role'],set()):raise AccessError('当前账号没有执行此操作的权限。')


def require_csrf(expected,supplied):
    if not supplied or not hmac.compare_digest(expected,supplied):raise AccessError('页面验证已失效，请刷新后重试。')


def change_password(con,user,current,new):
    row=con.execute('SELECT * FROM lan_users WHERE id=?',(user['id'],)).fetchone()
    if not verify_password(row,current):raise AccessError('当前密码不正确。')
    password_valid(new)
    if current==new:raise ValueError('新密码需与当前密码不同。')
    con.execute('UPDATE lan_users SET password_hash=?,must_change=0 WHERE id=?',(HASHER.hash(new),user['id']))
    con.execute('DELETE FROM lan_sessions WHERE user_id=?',(user['id'],))


def update_user(con,actor,user_id,values):
    row=con.execute('SELECT * FROM lan_users WHERE id=?',(user_id,)).fetchone()
    if row is None:raise ValueError('账号不存在。')
    if 'expected_user' in values and values['expected_user']!=public_user(row):
        raise ValueError('账号资料已变化，请刷新后重试。')
    username=username_valid(values.get('username',row['username']))
    role=values.get('role',row['role'])
    active=values.get('active',row['active'])
    if role not in ROLES or type(active) not in (bool,int) or active not in (0,1):raise ValueError('账号状态或角色无效。')
    display=str(values.get('display_name',row['display_name'])).strip()
    if not display or len(display)>60:raise ValueError('姓名需为 1～60 个字符。')
    if row['role']=='admin' and row['active'] and (role!='admin' or not active):
        admins=con.execute("SELECT COUNT(*) FROM lan_users WHERE role='admin' AND active=1").fetchone()[0]
        if admins<=1:raise ValueError('必须保留至少一个可用的管理员账号。')
    if user_id==actor['id'] and (role!='admin' or not active):raise ValueError('不能在当前会话中停用或降低自己的权限。')
    try:
        con.execute('UPDATE lan_users SET username=?,display_name=?,role=?,active=? WHERE id=?',
                    (username,display,role,int(active),user_id))
    except sqlite3.IntegrityError as exc:raise ValueError('该账号已存在，请换一个账号。') from exc
    if 'password' in values:
        if user_id==actor['id']:raise ValueError('请使用“修改我的密码”。')
        con.execute('UPDATE lan_users SET password_hash=?,must_change=1 WHERE id=?',
                    (HASHER.hash(password_valid(values['password'])),user_id))
    con.execute('DELETE FROM lan_sessions WHERE user_id=?',(user_id,))
    return public_user(con.execute('SELECT * FROM lan_users WHERE id=?',(user_id,)).fetchone())


def delete_user(con,actor,user_id,expected_username):
    authorize(actor,'users')
    if user_id==actor['id']:raise ValueError('不能删除当前登录的账号。')
    row=con.execute('SELECT * FROM lan_users WHERE id=?',(user_id,)).fetchone()
    if row is None:raise ValueError('账号不存在，请刷新账号列表。')
    if row['username']!=expected_username:raise ValueError('账号信息已变化，请刷新后重试。')
    if row['role']=='admin' and row['active']:
        admins=con.execute("SELECT COUNT(*) FROM lan_users WHERE role='admin' AND active=1").fetchone()[0]
        if admins<=1:raise ValueError('必须保留至少一个可用的管理员账号。')
    reserve_existing_account_ids(con)
    con.execute('DELETE FROM lan_sessions WHERE user_id=?',(user_id,))
    con.execute('DELETE FROM lan_requests WHERE user_id=?',(user_id,))
    con.execute('DELETE FROM lan_users WHERE id=?',(user_id,))
    return public_user(row)
