"""微信独立发布队列：复用通知正文、图片与 Markdown 文件，不调用内容生成器。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import tempfile
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests
from src.background_tasks import BackgroundPool
from loguru import logger as log
DEFAULT_STATE_DIR = Path(__file__).resolve().parent.parent / 'data' / 'wechat'
CDN_BASE_URL = 'https://novac2c.cdn.weixin.qq.com/c2c'

FAILURE_REASONS = {
    'unknown': '未识别的异常',
    'response_not_object': '响应不是 JSON 对象',
    'missing_success': '响应缺少成功确认',
    'unexpected_response': '响应结构不符合接口约定',
    'empty_body': 'HTTP 请求完成但响应正文为空',
    'invalid_json': '响应不是有效 JSON',
    'timeout': '请求超时，无法确认服务端是否已处理',
    'connection': '连接中断，无法确认服务端是否已处理',
    'http_error': 'HTTP 请求失败，无法确认服务端是否已处理',
}


class SessionExpired(Exception):
    """SDK 已知的 -14 登录凭证失效。"""


class Rejected(Exception):
    """服务端明确拒绝；不携带可能含凭证的响应文本。"""

    def __init__(self, ret=None, errcode=None):
        def numeric(value):
            if type(value) is int and -(2 ** 31) <= value < 2 ** 31:
                return value
            if isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,10}', value):
                number = int(value)
                return number if -(2 ** 31) <= number < 2 ** 31 else None
            return None
        self.ret, self.errcode = numeric(ret), numeric(errcode)
        # -2 可能涉及会话或连续发送限制，并不能确定就是 token 过期。
        self.context_restricted = -2 in (self.ret, self.errcode)
        super().__init__('服务端明确拒绝请求')


class Uncertain(Exception):
    """发送结果不明，禁止自动重发。"""

    def __init__(self, reason: str = 'unknown'):
        self.reason = reason if reason in FAILURE_REASONS else 'unknown'
        super().__init__(self.reason)


def failure_reason(error: Exception) -> str:
    """只返回固定描述或 HTTP 数字，不展示响应、URL、收件人和原始异常。"""
    if isinstance(error, Uncertain):
        return FAILURE_REASONS[error.reason]
    if isinstance(error, SessionExpired):
        return '登录已失效（-14）'
    if isinstance(error, Rejected):
        codes = ', '.join(f'{key}={value}' for key, value in
                          [('ret', error.ret), ('errcode', error.errcode)] if value is not None)
        return '服务端明确拒绝请求' + (f'（{codes}）' if codes else '（未提供数字错误码）')
    if isinstance(error, requests.exceptions.JSONDecodeError):
        return FAILURE_REASONS['empty_body' if not error.doc.strip() else 'invalid_json']
    if isinstance(error, (requests.Timeout, TimeoutError)):
        return FAILURE_REASONS['timeout']
    if isinstance(error, requests.ConnectionError):
        return FAILURE_REASONS['connection']
    if isinstance(error, RuntimeError):
        match = re.match(r'^ilink/bot/[a-z_]+ ([1-5][0-9]{2}):', str(error))
        if match:
            return f'HTTP {match[1]}，无法确认服务端是否已处理'
    return FAILURE_REASONS['unknown']


def task_item_label(task) -> str:
    """显示当前项类型和序号，不泄露通知正文与文件名。"""
    assets = json.loads(task['images'])
    position = task['position']
    has_text = bool(task['text'])
    if has_text and position == 0:
        kind = '正文'
    else:
        index = position - int(has_text)
        kind = ('Markdown 文件' if assets[index].get('kind') == 'file' else '图片') if index < len(assets) else '已结束'
    return f'{kind}（第 {position + 1}/{int(has_text) + len(assets)} 项）'


def check_response(response: dict) -> None:
    if not isinstance(response, dict):
        raise Uncertain('response_not_object')
    codes = [response.get(key) for key in ('ret', 'errcode')]
    if any(str(code) == '-14' for code in codes):
        raise SessionExpired()
    if any(code not in (None, 0, '0') for code in codes):
        raise Rejected(response.get('ret'), response.get('errcode'))
    if not any(code in (0, '0') for code in codes):
        raise Uncertain('missing_success')


def check_send_response(response: dict) -> None:
    """sendmessage 的 ret 为可选字段；HTTP 成功且 JSON 为 {} 也是合法回包。"""
    if isinstance(response, dict) and 'ret' not in response and 'errcode' not in response:
        # 对照腾讯 SendMessageResp；不把未知错误对象或非 JSON 的空正文当成功。
        if not set(response).issubset({'message_id', 'errmsg'}) or response.get('errmsg'):
            raise Uncertain('unexpected_response')
        if 'message_id' in response:
            value = response['message_id']
            if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit():
                raise Uncertain('unexpected_response')
        response = {**response, 'ret': 0}
    check_response(response)


def check_upload_response(response: dict) -> None:
    """上传地址接口可直接返回地址/参数，不要求同时出现零值返回码。"""
    valid_address = isinstance(response, dict) and any(
        isinstance(response.get(key), str) and response[key].strip()
        for key in ('upload_full_url', 'upload_param')
    )
    if valid_address and 'ret' not in response and 'errcode' not in response:
        response = {**response, 'ret': 0}
    check_response(response)
    if not valid_address:
        raise Uncertain('unexpected_response')


def check_updates(response: dict) -> dict:
    """接收接口可省略零值返回码；仅在消息/游标结构有效时接受此形式。"""
    if not isinstance(response, dict):
        raise Uncertain()
    normalized = dict(response)
    if 'ret' not in response and 'errcode' not in response:
        if 'msgs' not in response and 'get_updates_buf' not in response:
            raise Uncertain()
        normalized['ret'] = 0
    check_response(normalized)
    if ('msgs' in response and (not isinstance(response['msgs'], list)
                               or not all(isinstance(msg, dict) for msg in response['msgs']))):
        raise Uncertain()
    if 'get_updates_buf' in response and not isinstance(response['get_updates_buf'], str):
        raise Uncertain()
    return normalized


def validate_credentials(info: dict) -> None:
    if not all(isinstance(info.get(k), str) and info[k] for k in ('botToken', 'accountId', 'baseUrl')):
        raise ValueError('登录凭证不完整，请重新扫码')
    url = urlsplit(info['baseUrl'])
    host = url.hostname or ''
    if (url.scheme != 'https' or not (host == 'ilinkai.weixin.qq.com' or host.endswith('.weixin.qq.com'))
            or url.username or url.password or url.port not in (None, 443) or url.query or url.fragment):
        raise ValueError('登录服务地址不可信')


class SDKTransport:
    """适配已核实的 weixin-ilink 0.3.5，不使用会丢弃返回码的高层发送方法。"""

    def __init__(self, credentials: dict):
        from weixin_ilink import ILinkClient
        validate_credentials(credentials)
        self.client = ILinkClient(base_url=credentials['baseUrl'], token=credentials['botToken'],
                                  api_timeout=15, long_poll_timeout=15)

    def poll(self, cursor: str) -> dict:
        from weixin_ilink import api
        response = api.get_updates(self.client.opts, cursor)
        return check_updates(response)

    def image_item(self, path: Path, recipient: str) -> dict:
        from weixin_ilink import media
        return media.image_item(self._upload(path, recipient, media_type=1))

    def file_item(self, path: Path, recipient: str, filename: str) -> dict:
        from weixin_ilink import media
        return media.file_item(self._upload(path, recipient, media_type=3), filename)

    def _upload(self, path: Path, recipient: str, media_type: int):
        # SDK 的 upload_file 也忽略 getuploadurl 返回码；在上传前显式检查。
        from weixin_ilink import api, cdn, media
        content = path.read_bytes()
        key, filekey = secrets.token_bytes(16), secrets.token_hex(16)
        size = cdn.aes_ecb_padded_size(len(content))
        response = api.get_upload_url(self.client.opts, {
            'filekey': filekey, 'media_type': media_type, 'to_user_id': recipient,
            'rawsize': len(content), 'rawfilemd5': hashlib.md5(content).hexdigest(),
            'filesize': size, 'no_need_thumb': True, 'aeskey': key.hex(),
        })
        check_upload_response(response)
        query = cdn.upload_buffer_to_cdn(
            buf=content, aeskey=key, filekey=filekey,
            upload_full_url=response.get('upload_full_url'),
            upload_param=response.get('upload_param'), cdn_base_url=CDN_BASE_URL, timeout=30,
        )
        return media.UploadedFile(filekey, query, key.hex(), len(content), size)

    def send(self, recipient: str, context: str, item: dict, client_id: str) -> None:
        from weixin_ilink import api
        try:
            response = api.send_message(self.client.opts, {
                'from_user_id': '', 'to_user_id': recipient, 'client_id': client_id,
                'message_type': 2, 'message_state': 2, 'context_token': context,
                'item_list': [item],
            })
        except requests.exceptions.JSONDecodeError as error:
            raise Uncertain('empty_body' if not error.doc.strip() else 'invalid_json') from None
        except requests.Timeout:
            raise Uncertain('timeout') from None
        except requests.ConnectionError:
            raise Uncertain('connection') from None
        except Exception:
            # 包括超时、HTTP 错误、连接中断和响应解析失败：不能证明没有送达。
            raise Uncertain('http_error') from None
        check_send_response(response)


class StateStore:
    """私有目录中的 SQLite：凭证、会话、游标及逐项发送进度一起持久化。"""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / 'state.sqlite3'
        self.lock_file = None

    def open(self) -> None:
        if self.directory.is_symlink():
            raise ValueError('微信状态目录不能是符号链接')
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        for path in self.directory.iterdir():
            if path.is_symlink():
                raise ValueError('微信状态文件不能是符号链接')
        lock_path = self.directory / 'worker.lock'
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        self.lock_file = os.fdopen(fd, 'r+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.lock_file.write(b'0')
                self.lock_file.flush()
                self.lock_file.seek(0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            os.close(fd)
            os.chmod(self.path, 0o600)
            with self.connect() as db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS outbox (
                        id TEXT PRIMARY KEY, account TEXT NOT NULL, recipient TEXT NOT NULL,
                        text TEXT NOT NULL, images TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                        next_at REAL NOT NULL DEFAULT 0, created REAL NOT NULL
                    );
                    UPDATE outbox SET status='uncertain' WHERE status='sending';
                    UPDATE outbox SET status='pending' WHERE status='preparing';
                ''')
                columns = {row['name'] for row in db.execute('PRAGMA table_info(outbox)')}
                if 'last_error' not in columns:
                    db.execute("ALTER TABLE outbox ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
                if 'prepared_item' not in columns:
                    db.execute("ALTER TABLE outbox ADD COLUMN prepared_item TEXT NOT NULL DEFAULT ''")
                if 'updated' not in columns:
                    db.execute("ALTER TABLE outbox ADD COLUMN updated REAL NOT NULL DEFAULT 0")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self.lock_file:
            self.lock_file.close()
            self.lock_file = None

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=0.2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def load(self) -> dict:
        with self.connect() as db:
            row = db.execute('SELECT value FROM state WHERE id=1').fetchone()
        return json.loads(row[0]) if row else {}

    @staticmethod
    def write(db, state: dict) -> None:
        db.execute('INSERT OR REPLACE INTO state VALUES (1, ?)', (json.dumps(state),))

    def bind(self, credentials: dict, recipient: str, context: str, cursor: str = '') -> None:
        validate_credentials(credentials)
        if credentials.get('userId') not in (None, '', recipient):
            raise ValueError('收件人与扫码用户不一致')
        if not recipient or not context:
            raise ValueError('绑定缺少收件人或会话凭证')
        old = self.load()
        if old and (old['credentials']['accountId'] != credentials['accountId'] or old['recipient'] != recipient):
            raise ValueError('禁止更换已有队列的账号或收件人；请另行归档状态目录')
        with self.connect() as db:
            self.write(db, {'credentials': credentials, 'recipient': recipient,
                            'context': context, 'cursor': cursor, 'auth_required': False,
                            'context_revision': int(old.get('context_revision', 0)) + 1})
            db.execute("UPDATE outbox SET status='pending', attempts=0, next_at=0 "
                       "WHERE status IN ('waiting_login', 'waiting_context')")

    def accept_updates(self, response: dict) -> None:
        response = check_updates(response)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM state WHERE id=1').fetchone()
            if not row:
                return
            state = json.loads(row[0])
            refreshed = False
            for msg in response.get('msgs') or []:
                if (msg.get('message_type') == 1 and msg.get('from_user_id') == state['recipient']
                        and msg.get('to_user_id') in (None, '', state['credentials']['accountId'])
                        and isinstance(msg.get('context_token'), str) and msg['context_token']):
                    state['context'] = msg['context_token']
                    state['context_revision'] = int(state.get('context_revision', 0)) + 1
                    refreshed = True
            state['cursor'] = response.get('get_updates_buf', state.get('cursor', ''))
            self.write(db, state)
            if refreshed and not state.get('auth_required'):
                db.execute("UPDATE outbox SET status='pending', attempts=0, next_at=0 "
                           "WHERE status='waiting_context'")

    def expire(self, auth: bool, used_context: str = '', used_revision: int | None = None) -> None:
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            state = json.loads(db.execute('SELECT value FROM state WHERE id=1').fetchone()[0])
            if auth:
                state['auth_required'] = True
                db.execute("UPDATE outbox SET status='waiting_login' WHERE status IN ('pending','sending')")
            elif (state['context'] == used_context and
                  (used_revision is None or state.get('context_revision', 0) == used_revision)):
                state['context'] = ''
            else:
                # 发送失败期间轮询已拿到新会话，直接恢复尚未确认的这一项。
                db.execute("UPDATE outbox SET status='pending', attempts=0, next_at=0 "
                           "WHERE status='waiting_context'")
            self.write(db, state)


class WeChatPublisher:
    supports_files = True
    supports_idempotency_key = True
    channel_name = '微信'
    send_interval_seconds = 3
    prepared_item_ttl_seconds = 600

    def __init__(self, enabled: bool = False, state_dir: Path = DEFAULT_STATE_DIR,
                 max_attempts: int = 3, max_pending: int = 1000, transport_factory=SDKTransport):
        self.enabled = enabled
        self.store = StateStore(state_dir)
        self.max_attempts = max(1, min(int(max_attempts), 5))
        self.max_pending = max_pending
        self.transport_factory = transport_factory
        self.stop_event = threading.Event()
        self.threads: list[threading.Thread] = []
        self.ready = False
        self.assets_lock = threading.RLock()
        self.preparation_pool = None

    def open(self) -> None:
        if not self.enabled or self.ready:
            return
        self.store.open()
        self._clean_assets()
        self.ready = True

    def start(self) -> None:
        if not self.enabled or self.threads:
            return
        try:
            self.open()
            state = self.store.load()
            if not state:
                raise ValueError('尚未绑定')
            # 启动时检查依赖与凭证；后台线程不自动扫码或切换收件人。
            sender = self.transport_factory(state['credentials'])
            poller = self.transport_factory(state['credentials'])
            self.preparation_pool = BackgroundPool('wechat-media-upload', workers=2)
            for name, target, transport in [('wechat-sender', self._sender, sender),
                                             ('wechat-session', self._poller, poller)]:
                thread = threading.Thread(target=target, args=(transport,), name=name, daemon=True)
                self.threads.append(thread)
                thread.start()
        except Exception:
            self.enabled = False
            self.stop()
            log.warning('微信推送未启动：请检查依赖、绑定状态或是否有其他实例；原流程继续')

    def stop(self) -> None:
        self.stop_event.set()
        if self.preparation_pool:
            self.preparation_pool.close()
        for thread in self.threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1)
        # 不无限等待网络；进程锁保留到网络线程退出或进程结束。
        uploading = self.preparation_pool and bool(self.preparation_pool.keys)
        if not uploading and not any(thread.is_alive() for thread in self.threads):
            self.store.close()
            self.ready = False

    def _snapshot(self, name, kind: str = 'image') -> dict:
        source = Path(name).resolve()
        if kind == 'file' and source.suffix.lower() != '.md':
            raise ValueError('逐字稿附件必须是 Markdown 文件')
        directory = self.store.directory / ('files' if kind == 'file' else 'images')
        if directory.is_symlink():
            raise ValueError('附件缓存目录不能是符号链接')
        directory.mkdir(mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=directory, suffix='.tmp')
        try:
            digest = hashlib.sha256()
            with os.fdopen(fd, 'wb') as target, source.open('rb') as original:
                before = os.fstat(original.fileno())
                while chunk := original.read(1024 * 1024):
                    digest.update(chunk)
                    target.write(chunk)
                after = os.fstat(original.fileno())
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError('入队期间附件发生变化')
                target.flush()
                os.fsync(target.fileno())
            destination = directory / (digest.hexdigest() + ('.file' if kind == 'file' else '.image'))
            os.replace(temporary, destination)
            asset = {'path': str(destination), 'source': str(source), 'sha256': digest.hexdigest()}
            if kind == 'file':
                asset.update(kind='file', name=source.name)
            return asset
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _clean_assets(self) -> None:
        # 与入队共用锁，避免删除尚未提交到数据库的新副本。
        with self.assets_lock:
            with self.store.connect() as db:
                rows = db.execute("SELECT images FROM outbox WHERE status != 'done'").fetchall()
            try:
                retained = {asset['path'] for row in rows for asset in json.loads(row[0])}
            except (ValueError, TypeError, KeyError):
                log.warning('微信个别任务附件记录异常，暂缓清理缓存，继续处理其他通知')
                return
            for directory, suffix in [('images', '*.image'), ('files', '*.file')]:
                for path in (self.store.directory / directory).glob(suffix):
                    if str(path) not in retained:
                        path.unlink(missing_ok=True)
                for path in (self.store.directory / directory).glob('*.tmp'):
                    path.unlink(missing_ok=True)

    def enqueue(self, title: str, text: str = '', images=(), *, files=(),
                idempotency_key: str | None = None) -> str | bool:
        """只做本地入队与附件副本，不调用网络；title 不拼接到通知正文。"""
        if not self.enabled or not self.ready:
            return False
        try:
            with self.assets_lock:
                state = self.store.load()
                if not state:
                    return False
                account, recipient = state['credentials']['accountId'], state['recipient']
                stable_id = None
                if idempotency_key:
                    stable_id = hashlib.sha256(json.dumps(
                        ['dlr-idempotency-v1', account, recipient, idempotency_key],
                        ensure_ascii=False).encode()).hexdigest()
                    with self.store.connect() as db:
                        if db.execute('SELECT 1 FROM outbox WHERE id=?', (stable_id,)).fetchone():
                            return stable_id
                assets = [self._snapshot(name) for name in images]
                assets.extend(self._snapshot(name, kind='file') for name in files)
                if not text and not assets:
                    return False
                payload = json.dumps([account, recipient, text, assets], ensure_ascii=False)
                task_id = stable_id or hashlib.sha256(payload.encode()).hexdigest()
                with self.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    exists = db.execute('SELECT 1 FROM outbox WHERE id=?', (task_id,)).fetchone()
                    count = db.execute("SELECT count(*) FROM outbox WHERE status != 'done'").fetchone()[0]
                    if not exists and count < self.max_pending:
                        db.execute('INSERT INTO outbox (id,account,recipient,text,images,created) VALUES (?,?,?,?,?,?)',
                                   (task_id, account, recipient, text, json.dumps(assets), time.time()))
                    elif not exists:
                        log.warning('微信待发队列已满，本次未入队；请处理积压任务')
                        return False
                self._clean_assets()
                return task_id
        except Exception:
            log.warning('微信通知入队失败；原流程继续，请检查状态目录或附件文件')
            return False

    def _set_task(self, task_id: str, **changes) -> None:
        changes['updated'] = time.time()
        columns = ','.join(f'{key}=?' for key in changes)
        with self.store.connect() as db:
            db.execute(f'UPDATE outbox SET {columns} WHERE id=?', (*changes.values(), task_id))

    def delivery_status(self, task_id: str) -> str | None:
        """供日报等本地任务查询发送进度；不返回凭证、收件人或正文。"""
        if not self.ready:
            return None
        with self.store.connect() as db:
            row = db.execute('SELECT status FROM outbox WHERE id=?', (task_id,)).fetchone()
        return row['status'] if row else None

    def process_once(self, transport) -> bool:
        state = self.store.load()
        if not state or state.get('auth_required') or not state.get('context'):
            return False
        with self.store.connect() as db:
            task = db.execute(
                "SELECT * FROM outbox WHERE status='pending' AND next_at <= ? ORDER BY created,rowid LIMIT 1",
                (time.time(),),
            ).fetchone()
        if not task:
            return False
        try:
            return self._process_task(transport, state, task)
        except sqlite3.Error:
            raise
        except Exception:
            # 只隔离当前任务；已经确认完成的任务不可回退到可重试状态。
            with self.store.connect() as db:
                db.execute("UPDATE outbox SET status=CASE WHEN status='sending' THEN 'uncertain' ELSE 'failed' END, "
                           "last_error='任务处理异常，已隔离' WHERE id=? AND status IN ('pending','sending')",
                           (task['id'],))
            log.warning('微信任务处理异常，已隔离当前任务，继续后续通知')
            return True

    def _process_task(self, transport, state: dict, task) -> bool:
        if task['account'] != state['credentials']['accountId'] or task['recipient'] != state['recipient']:
            self._set_task(task['id'], status='failed')
            log.warning('微信任务账号不匹配，已隔离，禁止转发给其他收件人')
            return True
        assets = json.loads(task['images'])
        # 旧队列保存了当时的附件列表，不能按旧规则继续发原图或逐字稿 PNG。
        for asset in assets:
            source = Path(asset.get('source', asset['path']))
            old_transcript = source.suffix.lower() == '.png' and source.stem.endswith('逐字稿')
            old_post_image = ('类型：图文动态' in task['text'] and source.parent.name == '图片'
                              and source.name.startswith('图片_'))
            if asset.get('kind', 'image') == 'image' and (old_transcript or old_post_image):
                self._set_task(task['id'], status='failed')
                log.warning('微信旧任务包含已停用的附件，已暂停；请通过本地队列管理取消旧任务')
                return True
        position = task['position']
        total = bool(task['text']) + len(assets)
        try:
            # 私有副本保留原顺序，并在发送前校验未发送附件完整性。
            remaining = assets if position == 0 else assets[position - bool(task['text']):position - bool(task['text']) + 1]
            for asset in remaining:
                digest = hashlib.sha256()
                with Path(asset['path']).open('rb') as image:
                    while chunk := image.read(1024 * 1024):
                        digest.update(chunk)
                if digest.hexdigest() != asset['sha256']:
                    raise FileNotFoundError()
            if task['text'] and position == 0:
                item = {'type': 1, 'text_item': {'text': task['text']}}
            else:
                asset = assets[position - bool(task['text'])]
                prepared = json.loads(task['prepared_item']) if task['prepared_item'] else {}
                if (prepared.get('position') == position and isinstance(prepared.get('item'), dict)
                        and 0 <= time.time() - prepared.get('created', 0) < self.prepared_item_ttl_seconds):
                    item = prepared['item']
                else:
                    if self.preparation_pool is not None:
                        self._set_task(task['id'], status='preparing')
                        accepted = self.preparation_pool.submit(task['id'], self._prepare_attachment,
                                                                transport, dict(task), dict(asset))
                        if not accepted:
                            self._set_task(task['id'], status='pending', next_at=time.time() + 2)
                        return True
                    if asset.get('kind') == 'file':
                        item = transport.file_item(Path(asset['path']), task['recipient'], asset['name'])
                    else:
                        item = transport.image_item(Path(asset['path']), task['recipient'])
                    self._set_task(task['id'], prepared_item=json.dumps({
                        'position': position, 'created': time.time(), 'item': item,
                    }))
        except SessionExpired:
            self.store.expire(auth=True)
            log.warning('微信登录已失效，队列保留；请停止程序并重新扫码绑定')
            return False
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            self._set_task(task['id'], status='failed')
            log.warning('微信附件缺失、已变化或无法读取，任务已暂停')
            return True
        except Exception as error:
            self._retry(task, 'failed', f'{task_item_label(task)}；准备附件失败：{failure_reason(error)}')
            return True
        # 上传可能耗时几十秒，期间轮询已收到新消息；发送前重新取得最新凭证。
        state = self.store.load()
        if not state or state.get('auth_required') or not state.get('context'):
            return False
        if task['account'] != state['credentials']['accountId'] or task['recipient'] != state['recipient']:
            self._set_task(task['id'], status='failed', last_error='发送前绑定对象变化，已隔离任务')
            return True
        self._set_task(task['id'], status='sending')
        try:
            transport.send(task['recipient'], state['context'], item, f"dlr-{task['id']}-{position}")
        except SessionExpired:
            self.store.expire(auth=True)
            log.warning('微信登录已失效，队列保留；请停止程序并重新扫码绑定')
        except Rejected as error:
            final_status = 'waiting_context' if error.context_restricted else 'failed'
            exhausted = self._retry(task, final_status, f'{task_item_label(task)}；{failure_reason(error)}',
                                    base_delay=15 if error.context_restricted else 5)
            if exhausted and error.context_restricted:
                self.store.expire(auth=False, used_context=state['context'],
                                  used_revision=state.get('context_revision', 0))
                log.warning('微信返回 -2，可能受会话或连续发送限制；等待已绑定用户的新消息后续传，无法自动续期')
            elif exhausted:
                log.warning('微信任务被拒绝且已达重试上限，仅暂停该任务；会话仍保留，请按错误码排查')
        except Exception as error:
            detail = f'{task_item_label(task)}；{failure_reason(error)}'
            self._set_task(task['id'], status='uncertain', last_error=detail)
            log.warning('微信任务 {}：{}；发送结果不明，已停止该任务，避免重复发送；请人工核对',
                        task['id'][:12], detail)
        else:
            self._set_task(task['id'], position=position + 1, attempts=0, next_at=0,
                           status='done' if position + 1 == total else 'pending', last_error='', prepared_item='')
            if position + 1 == total:
                log.info('微信通知已获接口确认（不代表客户端已读）')
                self._clean_assets()
        return True

    def _prepare_attachment(self, transport, task: dict, asset: dict) -> None:
        try:
            if asset.get('kind') == 'file':
                item = transport.file_item(Path(asset['path']), task['recipient'], asset['name'])
            else:
                item = transport.image_item(Path(asset['path']), task['recipient'])
            self._set_task(task['id'], status='pending', prepared_item=json.dumps({
                'position': task['position'], 'created': time.time(), 'item': item,
            }))
        except SessionExpired:
            self._set_task(task['id'], status='waiting_login')
            self.store.expire(auth=True)
        except Exception as error:
            self._retry(task, 'failed', f'附件准备失败：{failure_reason(error)}')

    def _retry(self, task, exhausted_status: str, detail: str = '', base_delay: int = 5) -> bool:
        attempts = task['attempts'] + 1
        exhausted = attempts >= self.max_attempts
        self._set_task(task['id'], attempts=attempts,
                       status=exhausted_status if exhausted else 'pending',
                       next_at=time.time() + min(base_delay * 2 ** (attempts - 1), 60), last_error=detail)
        log.warning('微信任务 {}：{}；{}', task['id'][:12], detail,
                    '已暂停' if exhausted else '稍后有限重试')
        return exhausted

    def _sender(self, transport) -> None:
        recover_sending = False
        while not self.stop_event.is_set():
            try:
                if recover_sending:
                    with self.store.connect() as db:
                        db.execute("UPDATE outbox SET status='uncertain', last_error='发送期间状态写入异常，需核对' "
                                   "WHERE status='sending'")
                    recover_sending = False
                worked = self.process_once(transport)
            except Exception:
                # 数据库恢复后跳过结果不明的项，不重新发送可能已送达的消息。
                recover_sending = True
                log.warning('微信本地状态暂不可用，10 秒后重试；其他渠道继续')
                self.stop_event.wait(10)
                continue
            self.stop_event.wait(self.send_interval_seconds if worked else 2)

    def _poller(self, transport) -> None:
        failures = 0
        while not self.stop_event.is_set():
            try:
                state = self.store.load()
                if state.get('auth_required'):
                    return
                self.store.accept_updates(transport.poll(state.get('cursor', '')))
                failures = 0
            except SessionExpired:
                try:
                    self.store.expire(auth=True)
                except Exception:
                    failures += 1
                    log.warning('微信登录失效状态暂时无法保存，稍后重试；其他渠道继续')
                else:
                    log.warning('微信登录已失效，未发送任务保留；请重新扫码绑定')
                    return
            except Exception as error:
                failures += 1
                if failures == 1 or failures % 10 == 0:
                    log.warning('微信会话同步暂不可用（{}），正在退避等待；原流程继续',
                                failure_reason(error))
            self.stop_event.wait(min(2 ** min(failures, 6), 60) if failures else 1)
