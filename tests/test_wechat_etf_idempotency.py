from src.wechat_publisher import WeChatPublisher


def test_etf_idempotency_key_survives_restart_without_resnapshot(tmp_path):
    state_dir = tmp_path / 'wechat'
    image = tmp_path / 'report.png'
    image.write_bytes(b'first report')
    publisher = WeChatPublisher(enabled=True, state_dir=state_dir)
    publisher.open()
    publisher.store.bind({
        'accountId': 'test-account', 'botToken': 'test-token',
        'baseUrl': 'https://ilinkai.weixin.qq.com',
    }, recipient='test-recipient', context='test-context')
    key = 'etf-share:2026-12-04:preliminary:sample'
    first = publisher.enqueue('日报', '第一次', [image], idempotency_key=key)
    assert isinstance(first, str)
    assert publisher.delivery_status(first) == 'pending'
    publisher.stop()

    # 模拟入队后监控状态尚未落盘就退出；再次入队不产生第二条通知。
    image.unlink()
    restarted = WeChatPublisher(enabled=True, state_dir=state_dir)
    restarted.open()
    assert restarted.enqueue('日报', '重复尝试', [image], idempotency_key=key) == first
    with restarted.store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 1
        db.execute("UPDATE outbox SET status='done' WHERE id=?", (first,))
    assert restarted.delivery_status(first) == 'done'
    restarted.stop()
