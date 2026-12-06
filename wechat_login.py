"""微信首次扫码、会话绑定与队列检查；此入口不会发送微信消息。"""
from __future__ import annotations

import argparse
import errno
import re
import sqlite3

import requests
import secrets
import time

from src.wechat_publisher import (
    DEFAULT_STATE_DIR, SDKTransport, StateStore, validate_credentials,
    SessionExpired, Rejected, Uncertain, check_updates,
    task_item_label,
)


class BindingFailure(Exception):
    """只保留可展示的阶段与固定原因，不保存服务端响应内容。"""

    def __init__(self, stage: str, reason: str):
        self.stage = stage
        self.reason = reason
        super().__init__(f'{stage}：{reason}')


def http_status(error: Exception) -> int | None:
    if isinstance(error, requests.HTTPError) and error.response is not None:
        code = error.response.status_code
        return code if isinstance(code, int) and 100 <= code <= 599 else None
    if isinstance(error, RuntimeError):
        # SDK 将 HTTP 错误封装为 RuntimeError；仅提取固定前缀后的三位状态码。
        match = re.match(r'^(?:GET )?ilink/bot/[a-z_]+ ([1-5][0-9]{2}):', str(error))
        if match:
            return int(match[1])
    return None


def safe_error(error: Exception) -> str:
    if isinstance(error, BindingFailure):
        return f'阶段：{error.stage}；原因：{error.reason}'
    if isinstance(error, (ImportError, ModuleNotFoundError)):
        return '缺少运行依赖，请使用项目虚拟环境安装依赖后重试'
    if isinstance(error, requests.exceptions.SSLError):
        return 'HTTPS 证书验证失败，请检查系统时间、证书和代理设置'
    if isinstance(error, requests.exceptions.ProxyError):
        return '代理连接失败，请检查代理设置'
    if isinstance(error, requests.ConnectionError):
        return '无法连接微信服务，请检查网络、DNS 或代理'
    if isinstance(error, (requests.Timeout, TimeoutError)):
        return '等待超时，请重新扫码并在五分钟内发送本次终端显示的完整绑定码'
    if isinstance(error, SessionExpired):
        return '微信登录凭证已失效（-14），请重新扫码'
    if isinstance(error, Rejected):
        return '微信服务拒绝接收消息请求，请稍后重新扫码'
    if isinstance(error, (Uncertain, KeyError, requests.exceptions.JSONDecodeError)):
        return '微信响应缺少必要字段或格式异常，无法确认绑定'
    status = http_status(error)
    if status is not None:
        return f'微信服务返回 HTTP {status}，请检查网络或稍后重试'
    if isinstance(error, BlockingIOError) and error.errno in (errno.EACCES, errno.EAGAIN):
        return '微信状态目录被占用，请先停止主程序或另一个绑定窗口'
    if isinstance(error, PermissionError):
        return '无法读写微信状态目录，请检查当前用户的目录权限'
    if isinstance(error, sqlite3.Error):
        return '无法读写微信状态数据库，请检查磁盘空间、权限及是否有其他程序占用'
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return '磁盘空间不足，无法保存微信会话'
    # 仅展示本项目产生的固定错误，绝不直接输出 SDK 异常或响应文本。
    known = {
        '扫码账号与原绑定不一致，已拒绝替换', '收件人与扫码用户不一致',
        '登录凭证不完整，请重新扫码', '登录服务地址不可信',
        '绑定缺少收件人或会话凭证', '微信状态目录不能是符号链接',
        '微信状态文件不能是符号链接', '只能处理已暂停的任务',
        '只能确认发送结果不明的当前项',
        '禁止更换已有队列的账号或收件人；请另行归档状态目录',
    }
    if isinstance(error, ValueError) and str(error) in known:
        return str(error)
    return '发生未识别的内部错误；请提供本提示中的失败阶段，勿提供凭证或数据库'


def transient_error(error: Exception) -> bool:
    return (isinstance(error, (requests.ConnectionError, requests.Timeout))
            or http_status(error) in (429, 500, 502, 503, 504))


def bind(store: StateStore, login_fn=None, transport_factory=SDKTransport, timeout=300) -> None:
    stage = '加载登录依赖'
    try:
        if login_fn is None:
            from weixin_ilink import login
            login_fn = login

        def show_qr(content: str) -> None:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(content)
            qr.make(fit=True)
            print('请用目标收件人的微信扫描二维码并确认：')
            qr.print_ascii(invert=True)

        stage = '扫码登录'
        info = login_fn(on_qrcode=show_qr, on_status_change=lambda _: None)
        stage = '校验扫码账号'
        validate_credentials(info)
        old = store.load()
        if old and (old['credentials']['accountId'] != info['accountId']
                    or info.get('userId') not in (None, '', old['recipient'])):
            raise ValueError('扫码账号与原绑定不一致，已拒绝替换')
        expected_user = old.get('recipient') or info.get('userId')
        challenge = '绑定-' + secrets.token_hex(8)
        stage = '初始化会话'
        transport = transport_factory(info)
        print(f'请在刚绑定的微信机器人私聊中发送以下完整内容（本程序不会回复）：\n{challenge}')
        cursor = ''
        deadline = time.monotonic() + timeout
        failures = 0
        notices = set()
        stage = '接收绑定消息'
        while time.monotonic() < deadline:
            try:
                response = check_updates(transport.poll(cursor))
            except Exception as error:
                failures += 1
                if not transient_error(error) or failures >= 3:
                    raise
                print(f'接收消息暂时失败（{failures}/3）：{safe_error(error)}；正在重试，请保留当前窗口。')
                time.sleep(min(2 ** failures, max(0, deadline - time.monotonic())))
                continue
            failures = 0
            cursor = response.get('get_updates_buf', cursor)
            for msg in response.get('msgs') or []:
                user = msg.get('from_user_id')
                items = msg.get('item_list') or []
                if not isinstance(items, list) or msg.get('message_type') != 1:
                    continue
                matches = any(isinstance(item, dict) and item.get('type') == 1
                              and isinstance(item.get('text_item'), dict)
                              and isinstance(item['text_item'].get('text'), str)
                              and item['text_item']['text'].strip() == challenge for item in items)
                if not matches:
                    if user == expected_user:
                        reason = '已收到扫码用户的消息，但绑定码不匹配；请复制本次终端显示的完整绑定码。'
                    else:
                        continue
                elif not user or (expected_user and user != expected_user):
                    reason = '收到绑定码，但发送者与扫码用户不一致；请使用扫码的微信发送。'
                elif msg.get('to_user_id') not in (None, '', info['accountId']):
                    reason = '收到绑定码，但目标机器人与扫码账号不一致；已拒绝绑定。'
                elif not isinstance(msg.get('context_token'), str) or not msg['context_token']:
                    reason = '收到绑定码，但消息缺少会话凭证；请再发送一次绑定码。'
                else:
                    stage = '保存绑定会话'
                    store.bind(info, user, msg['context_token'], cursor)
                    print('绑定成功，凭证与会话已保存。此入口没有发送任何消息。')
                    return
                if reason not in notices:
                    print(reason)
                    notices.add(reason)
            time.sleep(1)
        raise TimeoutError()
    except Exception as error:
        raise BindingFailure(stage, safe_error(error)) from None


def main() -> int:
    parser = argparse.ArgumentParser(description='微信扫码绑定与本地队列管理（不发送消息）')
    parser.add_argument('command', choices=['login', 'status', 'retry', 'cancel', 'delivered'])
    parser.add_argument('task_id', nargs='?', help='status 中显示的完整任务编号')
    args = parser.parse_args()
    store = StateStore(DEFAULT_STATE_DIR)
    stage = '打开本地状态目录'
    try:
        store.open()
        stage = '读取或管理本地队列'
        if args.command == 'login':
            bind(store)
        elif args.command == 'status':
            state = store.load()
            print('已绑定' if state else '尚未绑定')
            if state:
                print('需要重新扫码' if state.get('auth_required') else
                      ('已保存会话' if state.get('context') else '等待已绑定用户发送消息刷新会话'))
            with store.connect() as db:
                for row in db.execute('SELECT status,count(*) FROM outbox GROUP BY status'):
                    print(f'{row[0]}: {row[1]}')
                for row in db.execute("SELECT * FROM outbox WHERE status != 'done' ORDER BY created"):
                    print(f"{row['id']}  状态={row['status']}  当前项={task_item_label(row)}")
                    if row['last_error']:
                        print(f"  最近原因：{row['last_error']}")
        else:
            with store.connect() as db:
                row = db.execute('SELECT * FROM outbox WHERE id=?', (args.task_id,)).fetchone()
                if not row or row['status'] not in ('uncertain', 'failed', 'waiting_context', 'waiting_login'):
                    raise ValueError('只能处理已暂停的任务')
                if args.command == 'cancel':
                    db.execute("UPDATE outbox SET status='done',prepared_item='' WHERE id=?", (args.task_id,))
                elif args.command == 'delivered':
                    import json
                    if row['status'] != 'uncertain':
                        raise ValueError('只能确认发送结果不明的当前项')
                    position = row['position'] + 1
                    total = bool(row['text']) + len(json.loads(row['images']))
                    db.execute("UPDATE outbox SET position=?,status=?,attempts=0,next_at=0,last_error='',prepared_item='' WHERE id=?",
                               (position, 'done' if position >= total else 'pending', args.task_id))
                else:
                    db.execute("UPDATE outbox SET status='pending',attempts=0,next_at=0,last_error='' WHERE id=?", (args.task_id,))
            print('本地队列已更新；此入口未发送消息，重启主程序后才会处理待发项。')
        return 0
    except KeyboardInterrupt:
        print('已取消，未发送消息。')
        return 1
    except Exception as error:
        detail = safe_error(error) if isinstance(error, BindingFailure) else f'阶段：{stage}；原因：{safe_error(error)}'
        print(f'操作未完成：{detail}。未发送消息。')
        return 1
    finally:
        store.close()


if __name__ == '__main__':
    raise SystemExit(main())
