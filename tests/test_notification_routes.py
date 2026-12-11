from src.notification_dispatcher import NotificationDispatcher, configure_notification_routes


def test_only_bilibili_monitor_route_can_publish_to_bilibili():
    class Publisher:
        enabled = True

        def __init__(self, name):
            self.channel_name = name
            self.messages = []

        def enqueue(self, title, text, images):
            self.messages.append(text)
            return True

    bilibili, wechat = Publisher('B站'), Publisher('微信')
    general, bilibili_updates = NotificationDispatcher(), NotificationDispatcher()
    configure_notification_routes(general, bilibili_updates, bilibili, wechat)

    assert general.enqueue('', '直播与抖音通知') == 1
    assert bilibili_updates.enqueue('', 'B站动态监控通知') == 2
    assert bilibili.messages == ['B站动态监控通知']
    assert wechat.messages == ['直播与抖音通知', 'B站动态监控通知']


def test_idempotency_key_is_forwarded_only_to_supported_channels():
    class Publisher:
        enabled = True

        def __init__(self, supports_idempotency_key):
            self.supports_idempotency_key = supports_idempotency_key
            self.keys = []

        def enqueue(self, title, text, images, *, idempotency_key=None):
            self.keys.append(idempotency_key)
            return 'task'

    supported = Publisher(True)
    unsupported = Publisher(False)
    dispatcher = NotificationDispatcher()
    dispatcher.publishers[:] = [supported, unsupported]

    assert dispatcher.enqueue('标题', '正文', idempotency_key='live-segment-003') == 2
    assert supported.keys == ['live-segment-003']
    assert unsupported.keys == [None]
