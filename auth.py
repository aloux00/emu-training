import hashlib
import hmac
import os
import secrets
import threading
import time
import jwt
import datetime
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
import db
from sqlmodel import Session, select
import models


# ---------- 登录防暴破（进程内状态，单 worker 部署足够） ----------
MAX_LOGIN_FAILS = 5          # 连续失败次数上限
LOGIN_LOCK_SECONDS = 15 * 60  # 触发后锁定时长
DEFAULT_PASSWORDS = {"123456", "admin123"}  # 首次登录需强制修改的弱口令

_login_state = {}            # username -> [连续失败数, 解锁时间戳(0=未锁)]
_login_lock = threading.Lock()


def is_default_password(pw: str) -> bool:
    return (pw or "").strip() in DEFAULT_PASSWORDS


def login_locked(username: str) -> bool:
    """账号是否处于锁定冷却期。"""
    with _login_lock:
        st = _login_state.get(username)
        if not st:
            return False
        if st[1] and time.time() < st[1]:
            return True
        if st[1]:  # 冷却已过，清掉状态
            _login_state.pop(username, None)
        return False


def login_lock_seconds_left(username: str) -> int:
    with _login_lock:
        st = _login_state.get(username)
        if st and st[1] and st[1] > time.time():
            return int(st[1] - time.time()) + 1
        return 0


def login_fail(username: str) -> int:
    """记录一次失败，返回剩余可尝试次数（0 = 本次触发锁定）。"""
    with _login_lock:
        st = _login_state.setdefault(username, [0, 0.0])
        st[0] += 1
        if st[0] >= MAX_LOGIN_FAILS:
            st[1] = time.time() + LOGIN_LOCK_SECONDS
            st[0] = 0  # 锁定后从头计数
            return 0
        return MAX_LOGIN_FAILS - st[0]


def login_ok(username: str):
    with _login_lock:
        _login_state.pop(username, None)


def _load_secret() -> str:
    """JWT 签名密钥：优先读环境变量 TEACH_SECRET，否则读本地 secret.key（没有就随机生成并保存）。

    绝不能把密钥写死在代码里——仓库是公开的，密钥泄漏等于任何人都能伪造管理员令牌。
    密钥文件不入 git（见 .gitignore），换机器部署时把 secret.key 一起拷贝即可保持登录态；
    不拷贝也能用，只是所有人需要重新登录一次。
    """
    env = (os.environ.get("TEACH_SECRET") or "").strip()
    if env:
        return env
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "secret.key")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                val = f.read().strip()
            if len(val) >= 32:
                return val
        val = secrets.token_hex(32)
        with open(path, "w", encoding="utf-8") as f:
            f.write(val)
        print("[auth] 已生成新的 JWT 密钥并保存到 secret.key（请勿提交到 git；所有用户需重新登录一次）", flush=True)
        return val
    except Exception as e:
        print("[auth] 无法读取/创建 secret.key（%s），本次运行使用临时密钥，重启后登录态会失效" % e, flush=True)
        return secrets.token_hex(32)


SECRET = _load_secret()
ALGO = "HS256"
oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 100000).hex()
    return f"{salt}:{h}"


def verify_password(pw: str, stored: str) -> bool:
    if not stored or ":" not in stored:
        return False
    salt, h = stored.split(":", 1)
    try:
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 100000).hex()
    except ValueError:  # 非法 salt
        return False
    # 恒定时间比较，避免时序侧信道
    return hmac.compare_digest(h, calc)


def _pwd_fingerprint(password_hash: str) -> str:
    """密码哈希指纹（前 12 位）。改密码后指纹变化，旧 token 随之失效。"""
    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:12]


def create_token(user_id: int, password_hash: str = "") -> str:
    # 有效期 7 天：避免隔天打开系统就被判过期（教学系统为单人使用，无需短时效）
    # v=密码指纹：改密/重置后旧令牌立即失效，无需等待 7 天自然过期
    exp = datetime.datetime.utcnow() + datetime.timedelta(days=7)
    payload = {"sub": str(user_id), "exp": exp, "v": _pwd_fingerprint(password_hash)}
    return jwt.encode(payload, SECRET, algorithm=ALGO)


def get_current_user(token: str = Depends(oauth2)):
    try:
        payload = jwt.decode(token, SECRET, algorithms=[ALGO])
        uid = int(payload["sub"])
    except Exception:
        raise HTTPException(status_code=401, detail="无效或过期的令牌")
    with Session(db.engine) as s:
        u = s.get(models.User, uid)
        if not u or not u.is_active:
            raise HTTPException(status_code=401, detail="用户不存在或已禁用")
        # 旧令牌无 v 字段（改版前签发的）：放行一次但被后续改密流程淘汰；
        # 带 v 的令牌必须与当前密码指纹一致 → 改密后旧令牌即刻失效
        if "v" in payload and not hmac.compare_digest(str(payload.get("v", "")), _pwd_fingerprint(u.password_hash)):
            raise HTTPException(status_code=401, detail="密码已变更，请重新登录")
        return u


def admin_only(user: models.User = Depends(get_current_user)):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def staff_only(user: models.User = Depends(get_current_user)):
    """教务操作（排课、考核、名单维护）：管理员或教务可用，教师/学生只读。"""
    if user.role not in ("admin", "jiaowu"):
        raise HTTPException(status_code=403, detail="需要管理员或教务权限")
    return user
